"""Three-layer local memory store for neuro-chat.

Layers:
  1. Recent buffer: last N verbatim turns in ``memory/recent.jsonl``.
  2. Rolling summary: ``memory/summary.md``, updated every M turns.
  3. Semantic retrieval: ``memory/vectors.db`` using ``sqlite-vec`` + local MiniLM
     embeddings from ``fastembed`` (ONNX, no torch, zero API calls).

A search finds facts first, then facts that the nightly pass linked to them, and old messages only in the places that
are left. What is hardly like the query is not found at all, so small talk brings up nothing.

A search ranks by similarity. Importance and age only decide between entries that are about as similar (``relevance``), or what was
said once and long ago could not be found again. The nightly pass (``core/features/consolidation.py``) sets the importance, and marks an
entry that another one replaces with ``superseded_by``: such an entry stays in the database but is not found any more.

The points of the owner's old conversations (``core/features/episodes.py``) are entries of kind ``episode``, with a search of their
own, so that they never take the place of a fact.

Every entry in ``vectors.db`` belongs to one speaker: ``OWNER``, or a guest's Discord user id. The
recent buffer and the summary are made from the owner's terminal chats only.
"""

from __future__ import annotations

from collections.abc import Awaitable, Callable, Sequence, Set
from dataclasses import dataclass
from datetime import datetime, timezone, tzinfo
import json
from pathlib import Path
import re
import sqlite3
import struct
import sys
import threading
from typing import Any

from core.config import AppConfig
from core.files import read_if_there
from core.history import parse_ts
from core.learned import Learned

DEFAULT_EMBEDDING_DIM = 384
DEFAULT_IMPORTANCE = 1.5  # of 1 to 5
FRESHNESS_PER_DAY = 0.97
IMPORTANCE_BONUS = 0.01  # similarity that one step of importance is worth
FRESHNESS_BONUS = 0.02  # similarity that a new entry has over a very old one
# "should i take him to the vet" says nothing without the message before it. What was said just before counts this much.
CONTEXT_WEIGHT = 0.7
MAX_VECTORS_KEPT = 8
CONTEXT_MAX_CHARS = 100  # the end of it: that is where a question stands, and 200 take 15 ms to embed instead of 9
CANDIDATES_PER_RESULT = 8  # how many of the closest entries are ranked for each one returned
MAX_KNN = 4096  # sqlite-vec's limit for k
# How like the query an entry must be (1 = the same). Measured with all-MiniLM-L6-v2 on real facts: "lol" and "what's up" reach
# 0.21 with any fact, a question about one 0.3 and more. Messages are all alike in tone, so they need more.
MIN_FACT_SIMILARITY = 0.22
MIN_TURN_SIMILARITY = 0.4
MIN_EPISODE_SIMILARITY = 0.3  # "resit is in 2 weeks" reaches 0.33 with its own point, small talk mostly less than 0.25 with any
MIN_SIMILARITY = {"fact": MIN_FACT_SIMILARITY, "turn": MIN_TURN_SIMILARITY, "episode": MIN_EPISODE_SIMILARITY}
# From here on a point of an old conversation says the same as a fact, so if the fact was forgotten, the point is hidden. Such
# pairs reached 0.48 to 0.77, others at most 0.47.
FORGOTTEN_SIMILARITY = 0.5
FORGOTTEN = "manual"  # in superseded_by: the owner forgot it on the brain page, or asked Neuro to
PINNED = "pinned"  # the topic of a fact that the owner pinned on the brain page
CORE_IMPORTANCE = 3.0  # from here on a fact is in every prompt, see ``core_facts``. The nightly pass seldom gives more than 4
MIN_TURN_CHARS = 20  # a shorter message ("hi", "alright cya") matches every other one, and says nothing
MAX_LINKED = 2  # facts per search that are only there because of a link
# Facts say "the user", who says "I". Without this, "what am I working on" is no closer to its facts than "lol".
_THIRD_PERSON = (
    (re.compile(r"\b(?:i['\u2019]?m|i am|am i)\b", re.IGNORECASE), "the user is"),
    (re.compile(r"\b(?:my|mine)\b", re.IGNORECASE), "the user's"),
    (re.compile(r"\b(?:i|me)\b", re.IGNORECASE), "the user"),
)
_SAVED_RE = re.compile(r"\s*\(saved \d{4}-\d\d-\d\d\)$")
# A slash command, or the answer that was stored right after it (``CompanionBrain.record_turns``).
_NOT_A_COMMAND = """
    AND NOT (role = 'user' AND content LIKE '/%')
    AND NOT (role = 'assistant' AND EXISTS (
        SELECT 1 FROM memory_entries asked WHERE asked.id = memory_entries.id - 1 AND asked.kind = 'turn'
        AND asked.role = 'user' AND asked.speaker_id = memory_entries.speaker_id AND asked.content LIKE '/%'))
"""
LEARNING_COLUMNS = {
    "importance": f"REAL DEFAULT {DEFAULT_IMPORTANCE}",
    "last_retrieved": "TEXT",
    "retrieve_count": "INTEGER DEFAULT 0",
    "superseded_by": "TEXT",  # id of the entry that replaces this one
    "topics": "TEXT",  # JSON array
    "category": "TEXT",
    "consolidated_at": "TEXT",
    "forgotten_at": "TEXT",  # when superseded_by became FORGOTTEN; NULL if that was before this column
}
LATEST_COLUMN = "forgotten_at"  # it came later than the others, so an upgrade for it alone has a backup file of its own
OWNER = "owner"  # speaker_id of the owner, wherever they talk from

Embedder = Callable[[str], Sequence[float]]
SummarizeCallable = Callable[[str], Awaitable[str]]


class MemoryBudgetExceeded(RuntimeError):
    """Raised when assembled memory + system + query exceeds max_prompt_tokens."""


class DamagedMemory(sqlite3.DatabaseError):
    """vectors.db cannot be read any more. The message is for the user. One that is only locked is not damaged."""


@dataclass(slots=True)
class MemoryContext:
    """Assembled prompt context and per-layer token estimates."""

    system_extra: str
    context_turns: list[dict[str, str]]
    layer_tokens: dict[str, int]
    retrieved: list[dict[str, Any]]


def _estimate_tokens(text: str) -> int:
    if not text:
        return 0
    return (len(text) + 3) // 4


def _serialize_vector(vec: Sequence[float]) -> bytes:
    return struct.pack(f"{len(vec)}f", *[float(v) for v in vec])


def _has_speakers(conn: sqlite3.Connection) -> bool:
    return any(row[1] == "speaker_id" for row in conn.execute("PRAGMA table_info(memory_entries)"))


def _entry_count(conn: sqlite3.Connection) -> int:
    return int(conn.execute("SELECT COUNT(*) FROM memory_entries").fetchone()[0])


def _add_speakers(conn: sqlite3.Connection, backup_path: Path) -> None:
    """Upgrade a database from before ``speaker_id``: everything in it becomes the owner's.

    ``memory_vectors`` is not touched. The old database is copied to ``backup_path`` first, and the change
    is undone if anything goes wrong. An older version of the app can still use the upgraded database.
    """
    if _has_speakers(conn):
        return
    if _entry_count(conn):
        backup = sqlite3.connect(str(backup_path))
        try:
            conn.backup(backup)
        finally:
            backup.close()
    conn.execute("BEGIN IMMEDIATE")
    try:
        if not _has_speakers(conn):  # the terminal and the service may both get here
            before = _entry_count(conn)
            conn.execute(f"ALTER TABLE memory_entries ADD COLUMN speaker_id TEXT NOT NULL DEFAULT '{OWNER}'")
            owned = conn.execute("SELECT COUNT(*) FROM memory_entries WHERE speaker_id = ?", (OWNER,)).fetchone()[0]
            if owned != before:
                raise RuntimeError(f"vectors.db upgrade undone: {before} entries before, {owned} after")
        conn.commit()
    except BaseException:
        conn.rollback()
        raise


def _columns(conn: sqlite3.Connection) -> set[str]:
    return {str(row[1]) for row in conn.execute("PRAGMA table_info(memory_entries)")}


def _add_learning(conn: sqlite3.Connection, vectors_path: Path) -> None:
    """Upgrade a database from before the nightly pass, or from before ``LATEST_COLUMN``: ``LEARNING_COLUMNS`` and the ``relations`` table.

    Like ``_add_speakers``: a copy first, all or nothing, and an older version of the app can still use the result.
    """
    has_relations = conn.execute("SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = 'relations'").fetchone()
    missing = LEARNING_COLUMNS.keys() - _columns(conn)
    if not missing and has_relations:
        return
    if _entry_count(conn):
        # The copy from before the nightly pass is not overwritten with one that the pass has already changed.
        name = "pre-forgotten" if has_relations and missing == {LATEST_COLUMN} else "pre-consolidation"
        backup = sqlite3.connect(str(vectors_path.with_name(f"{vectors_path.name}.{name}.bak")))
        try:
            conn.backup(backup)
        finally:
            backup.close()
    conn.execute("BEGIN IMMEDIATE")
    try:
        before = _entry_count(conn)
        present = _columns(conn)  # again: the terminal and the service may both get here
        for name, definition in LEARNING_COLUMNS.items():
            if name not in present:
                conn.execute(f"ALTER TABLE memory_entries ADD COLUMN {name} {definition}")
        conn.execute(
            """
            CREATE TABLE IF NOT EXISTS relations (
                src_id TEXT, dst_id TEXT, relation TEXT, created_at TEXT, PRIMARY KEY (src_id, dst_id, relation)
            )
            """
        )
        after = _entry_count(conn)
        if after != before:
            raise RuntimeError(f"vectors.db upgrade undone: {before} entries before, {after} after")
        conn.commit()
    except BaseException:
        conn.rollback()
        raise


def _was_before(ts: str, forgotten_at: str | None) -> bool:
    """Whether what happened at ``ts`` was already over when a fact was forgotten. If one of the two is not known, it counts as before."""
    at, forgotten = parse_ts(ts), parse_ts(forgotten_at)
    return at is None or forgotten is None or at <= forgotten


def relevance(similarity: float, importance: float | None, made_at: str | None, now: datetime) -> float:
    """What an entry is worth in a search: its similarity, and at most 0.07 for its importance and age."""
    try:
        made = datetime.fromisoformat(str(made_at))
        made = made if made.tzinfo is not None else made.replace(tzinfo=timezone.utc)
        days = max(0.0, (now - made).total_seconds() / 86400)
    except ValueError:
        days = 0.0
    weight = DEFAULT_IMPORTANCE if importance is None else float(importance)
    return similarity + IMPORTANCE_BONUS * weight + FRESHNESS_BONUS * FRESHNESS_PER_DAY**days


def third_person(text: str) -> str:
    """``text`` the way a fact about its writer would put it: "my cat" becomes "the user's cat"."""
    for pattern, replacement in _THIRD_PERSON:
        text = pattern.sub(replacement, text)
    return text


def with_day(fact: str, saved_at: object, tz: tzinfo | None) -> str:
    """A fact for the prompt. Two can disagree until the nightly pass, or for good, and only the day tells which one still holds."""
    at = parse_ts(saved_at)
    return f"{fact} (saved {at.astimezone(tz):%Y-%m-%d})" if at else fact


def without_day(text: str) -> str:
    """A fact as it is stored, from one that the model copied out of its prompt."""
    return _SAVED_RE.sub("", text)


def _log_embedder(name: str, dim: int) -> None:
    print(f"embedder: {name} ({dim}d)", file=sys.stderr)  # logs/service.log


def _default_load_embedder(model_name: str, cache_dir: str = "") -> tuple[Embedder, int]:
    """The local embedding model, downloaded on first use. ``cache_dir`` "" = fastembed's own default."""
    try:
        from fastembed import TextEmbedding
    except ImportError:  # its onnxruntime has no wheel for this Python (3.15, December 2026)
        return _load_sentence_transformer(model_name)

    full_name = model_name if "/" in model_name else f"sentence-transformers/{model_name}"
    model = TextEmbedding(model_name=full_name, threads=1, cache_dir=cache_dir or None)

    def embed(text: str) -> list[float]:
        return next(iter(model.embed([text]))).tolist()

    dim = int(model.embedding_size)
    _log_embedder("fastembed", dim)
    return embed, dim


def _load_sentence_transformer(model_name: str) -> tuple[Embedder, int]:
    """Stand-in where fastembed cannot be installed. The same model, so the vectors are interchangeable, but it
    needs torch and about 400 MB more RAM. Not in our dependencies: it only works where it is already installed."""
    try:
        from sentence_transformers import SentenceTransformer
    except ImportError:
        raise RuntimeError(
            "memory needs fastembed (Python 3.11 to 3.14), or an installed sentence-transformers"
        )  # the ImportError of fastembed stays in the traceback

    model = SentenceTransformer(model_name)
    dim = int(model.get_sentence_embedding_dimension())

    def embed(text: str) -> list[float]:
        return model.encode(text, normalize_embeddings=True).tolist()

    _log_embedder("sentence-transformers/torch", dim)
    return embed, dim


class MemoryStore:
    """Manages recent buffer, rolling summary, and sqlite-vec semantic retrieval."""

    def __init__(
        self,
        config: AppConfig,
        *,
        embedder: Embedder | None = None,
        embedding_dim: int = DEFAULT_EMBEDDING_DIM,
        base_dir: Path | str | None = None,
    ) -> None:
        self.config = config
        self.enabled = config.memory.enabled
        self.recent_buffer_size = config.memory.recent_buffer_size
        self.summarize_every_n_turns = config.memory.summarize_every_n_turns
        self.retrieval_top_k = config.memory.retrieval_top_k
        self.embedding_model = config.memory.embedding_model
        self.model_cache_dir = config.memory.model_cache_dir
        self.max_prompt_tokens = config.model.max_prompt_tokens

        root = Path(base_dir) if base_dir is not None else Path(".")
        self.memory_dir = root / config.paths.memory_dir
        self.logs_dir = root / config.paths.logs_dir
        self.recent_path = self.memory_dir / "recent.jsonl"
        self.summary_path = self.memory_dir / "summary.md"
        self.vectors_path = self.memory_dir / "vectors.db"
        self.budget_log_path = self.logs_dir / "memory_budget.jsonl"
        self.learned = Learned(self.memory_dir)

        self.memory_dir.mkdir(parents=True, exist_ok=True)
        self.logs_dir.mkdir(parents=True, exist_ok=True)

        self._embedder: Embedder | None = embedder
        self._embedder_lock = threading.Lock()  # the terminal loads the model in a thread
        self._embedding_dim = embedding_dim
        self._conn: sqlite3.Connection | None = None
        self._last_summarized_turn_count: int | None = None  # from the first message on, see ``maybe_summarize``
        self._vectors: dict[str, bytes] = {}  # see _vector
        # See forgotten_episode_points: a forgotten fact, as (id, when it was forgotten) -> the points it hides, of those up to an id
        self._hidden: dict[tuple[int, str | None], set[str]] = {}
        self._points_compared = 0

        if self.enabled:
            self._init_db()

    def _ensure_embedder(self) -> Embedder:
        with self._embedder_lock:
            if self._embedder is None:
                self._embedder, self._embedding_dim = _default_load_embedder(
                    self.embedding_model, self.model_cache_dir
                )
            return self._embedder

    def embed(self, text: str) -> Sequence[float]:
        """The vector of ``text``. Loads the model on first use; safe to call in a thread."""
        return self._ensure_embedder()(text)

    def preload(self) -> None:
        """Load the embedding model now, if it is not loaded yet. Blocking, and safe to call in a thread."""
        if self.enabled and self._embedder is None:
            self._ensure_embedder()

    def _init_db(self) -> None:
        conn = sqlite3.connect(str(self.vectors_path))
        try:
            self._prepare(conn)
        except sqlite3.DatabaseError as exc:
            conn.close()
            if (getattr(exc, "sqlite_errorcode", 0) & 0xFF) not in (sqlite3.SQLITE_CORRUPT, sqlite3.SQLITE_NOTADB):
                raise
            raise DamagedMemory(
                f"{self.vectors_path} is damaged ({exc}), and Neuro does not start without her memory. Close Neuro everywhere, look for a "
                "backup with python -m core.restore, and put it back with python -m core.restore <name>."
            ) from exc
        self._conn = conn

    def _prepare(self, conn: sqlite3.Connection) -> None:
        import sqlite_vec

        conn.enable_load_extension(True)
        sqlite_vec.load(conn)
        conn.enable_load_extension(False)

        conn.execute(
            f"""
            CREATE TABLE IF NOT EXISTS memory_entries (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                ts TEXT NOT NULL,
                role TEXT NOT NULL,
                kind TEXT NOT NULL DEFAULT 'turn',
                content TEXT NOT NULL,
                speaker_id TEXT NOT NULL DEFAULT '{OWNER}'
            )
            """
        )
        _add_speakers(conn, self.vectors_path.with_name(self.vectors_path.name + ".bak"))
        _add_learning(conn, self.vectors_path)
        conn.execute(
            f"""
            CREATE VIRTUAL TABLE IF NOT EXISTS memory_vectors USING vec0(
                entry_id INTEGER PRIMARY KEY,
                embedding FLOAT[{self._embedding_dim}] distance_metric=cosine
            )
            """
        )
        conn.commit()

    @property
    def connection(self) -> sqlite3.Connection | None:
        """The open database, for the nightly pass. Only for the thread that made this store."""
        return self._conn

    def close(self) -> None:
        if self._conn is not None:
            self._conn.close()
            self._conn = None

    def _now(self) -> datetime:
        return datetime.now(timezone.utc)

    def _now_iso(self) -> str:
        return self._now().isoformat()

    def _store_entry(self, role: str, content: str, kind: str, speaker_id: str = OWNER, ts: str | None = None) -> int:
        if not self.enabled or self._conn is None:
            return -1

        vec = self.embed(content)  # before the INSERT: if it fails, no entry without a vector may stay behind
        ts = ts or self._now_iso()
        cur = self._conn.execute(
            "INSERT INTO memory_entries (ts, role, kind, content, speaker_id) VALUES (?, ?, ?, ?, ?)",
            (ts, role, kind, content, speaker_id),
        )
        entry_id = int(cur.lastrowid)
        self._conn.execute(
            "INSERT INTO memory_vectors (entry_id, embedding) VALUES (?, ?)",
            (entry_id, _serialize_vector(vec)),
        )
        self._conn.commit()
        return entry_id

    def add_turn(self, role: str, content: str, speaker_id: str = OWNER, *, recent: bool = True) -> int:
        """Persist a conversation turn to vectors.db and, unless ``recent`` is false, to recent.jsonl.

        recent.jsonl belongs to the chat that the owner has open in the terminal: a guest's turn never goes there.
        """
        if not self.enabled:
            return -1

        if self._last_summarized_turn_count is None:
            self._last_summarized_turn_count = self.turn_count()
        entry_id = self._store_entry(role=role, content=content, kind="turn", speaker_id=speaker_id)
        if not recent or speaker_id != OWNER:
            return entry_id
        turns = self.read_recent()
        turns.append(
            {
                "id": entry_id,
                "ts": self._now_iso(),
                "role": role,
                "content": content,
            }
        )
        trimmed = turns[-self.recent_buffer_size :]
        with self.recent_path.open("w", encoding="utf-8") as f:
            for item in trimmed:
                f.write(json.dumps(item) + "\n")
        return entry_id

    def add_fact(self, content: str, speaker_id: str = OWNER) -> int:
        """Store a standalone verbatim fact in vectors.db so summaries cannot lose it."""
        return self._store_entry(role="system", content=content, kind="fact", speaker_id=speaker_id)

    def has_fact(self, content: str, speaker_id: str = OWNER) -> bool:
        """True if this speaker already has a fact with exactly this text (no embedding needed).

        One that was superseded does not count: what was once out of date can become true again.
        """
        if not self.enabled or self._conn is None:
            return False
        row = self._conn.execute(
            "SELECT 1 FROM memory_entries WHERE kind = 'fact' AND content = ? AND speaker_id = ? "
            "AND superseded_by IS NULL LIMIT 1",
            (content, speaker_id),
        ).fetchone()
        return row is not None

    def core_facts(self, speaker_id: str, limit: int = 8) -> list[dict[str, Any]]:
        """The facts that matter whatever is being talked about, such as an allergy: the pinned ones, then the most important, then the newest.

        Like the facts from ``retrieve``, but without a search, so it costs next to nothing on every turn.
        """
        if not self.enabled or self._conn is None or limit <= 0:
            return []
        rows = self._conn.execute(
            """
            SELECT id, ts, role, content, COALESCE(topics, '') LIKE ?1 AS pinned FROM memory_entries
            WHERE kind = 'fact' AND speaker_id = ?2 AND superseded_by IS NULL AND (importance >= ?3 OR topics LIKE ?1)
            ORDER BY pinned DESC, importance DESC, id DESC LIMIT ?4
            """,
            (f'%"{PINNED}"%', speaker_id, CORE_IMPORTANCE, limit),
        )
        return [{"id": row[0], "ts": row[1], "role": row[2], "kind": "fact", "content": row[3]} for row in rows]

    def add_episode_point(self, content: str, at: str) -> int:
        """Store one sentence about an old conversation of the owner's, for ``episode_points``. ``at``: when that was."""
        return self._store_entry(role="system", content=content, kind="episode", ts=at)

    def known_episode_points(self) -> set[str]:
        """Every such sentence that was ever stored."""
        if not self.enabled or self._conn is None:
            return set()
        return {str(row[0]) for row in self._conn.execute("SELECT content FROM memory_entries WHERE kind = 'episode'")}

    def episode_points(self, query: str, limit: int) -> list[str]:
        """The sentences about old conversations that are like the query, the best first."""
        if not self.enabled or self._conn is None or not query.strip():
            return []
        found = self._closest(self._query_vectors(query), "episode", limit, OWNER, self._now())
        return [item["content"] for item in found]

    def forgotten_episode_points(self) -> set[str]:
        """The sentences about old conversations that the owner hid, and those that say what a fact said which the owner made Neuro forget.

        Once the fact is restored, or was told again, the latter count again. A sentence about a conversation that ended after the
        forgetting is not hidden: whoever wrote it knew what was forgotten, and it is only about the same subject.
        """
        if not self.enabled or self._conn is None:
            return set()
        forgotten = [(int(row[0]), row[1]) for row in self._conn.execute(
            """
            SELECT id, forgotten_at FROM memory_entries WHERE kind = 'fact' AND speaker_id = ?1 AND superseded_by = ?2 AND content NOT IN (
                SELECT content FROM memory_entries WHERE kind = 'fact' AND speaker_id = ?1 AND superseded_by IS NULL)
            """,
            (OWNER, FORGOTTEN),
        )]
        self._hidden = {fact: points for fact, points in self._hidden.items() if fact in forgotten}
        # Each search takes some ms and this runs on every turn, so only what is new is compared: a new point with the facts
        # that are known here, and a new fact with every point.
        new = self._conn.execute(
            "SELECT id, content, ts FROM memory_entries WHERE kind = 'episode' AND id > ? ORDER BY id", (self._points_compared,)).fetchall()
        if len(new) >= len(self._hidden):
            self._hidden.clear()
        else:
            for point_id, content, ts in new:
                for fact_id, _content, _ts, forgotten_at in self._says_the_same(point_id, "fact"):
                    if (fact_id, forgotten_at) in self._hidden and _was_before(ts, forgotten_at):
                        self._hidden[fact_id, forgotten_at].add(str(content))
        if new:
            self._points_compared = int(new[-1][0])
        for fact in forgotten:
            if fact not in self._hidden:
                same = self._says_the_same(fact[0], "episode")
                self._hidden[fact] = {content for _id, content, ts, _forgotten_at in same if _was_before(ts, fact[1])}
        by_hand = self._conn.execute("SELECT content FROM memory_entries WHERE kind = 'episode' AND superseded_by = ?", (FORGOTTEN,))
        return {str(row[0]) for row in by_hand}.union(*(self._hidden[fact] for fact in forgotten))

    def _says_the_same(self, entry_id: int, kind: str) -> list[tuple[int, str, str, str | None]]:
        """The entries of a kind that say what this one says: id, text, ts, forgotten_at. Of facts, only the forgotten ones."""
        assert self._conn is not None
        rows = self._conn.execute(
            f"""
            SELECT e.id, e.content, e.ts, e.forgotten_at FROM memory_vectors v JOIN memory_entries e ON e.id = v.entry_id
            WHERE v.embedding MATCH (SELECT embedding FROM memory_vectors WHERE entry_id = ?) AND k = ? AND v.distance <= ?
              AND v.entry_id IN (SELECT id FROM memory_entries WHERE kind = ? {"AND superseded_by = ?" if kind == "fact" else ""})
            """,
            (entry_id, MAX_KNN, 1.0 - FORGOTTEN_SIMILARITY, kind, *([FORGOTTEN] if kind == "fact" else [])),
        )
        return [(int(found), str(content), str(ts), forgotten_at) for found, content, ts, forgotten_at in rows]

    def hide_episode_points(self, points: Sequence[str], hidden: bool) -> bool:
        """Hide these sentences, or show them again. False, and nothing is changed, if one is not in the database yet."""
        if self._conn is None or not self.known_episode_points().issuperset(points):
            return False
        old, new = (None, FORGOTTEN) if hidden else (FORGOTTEN, None)
        if self._conn.in_transaction:  # left open by a write that failed
            self._conn.commit()
        with self._conn:
            self._conn.executemany(
                "UPDATE memory_entries SET superseded_by = ?, forgotten_at = ? WHERE kind = 'episode' AND content = ? AND superseded_by IS ?",
                [(new, self._now_iso() if hidden else None, point, old) for point in points],
            )
        return True

    def turn_count(self) -> int:
        """Return total number of stored conversation turns."""
        if not self.enabled or self._conn is None:
            return 0
        row = self._conn.execute(
            "SELECT COUNT(*) FROM memory_entries WHERE kind = 'turn'"
        ).fetchone()
        return int(row[0]) if row else 0

    def vector_count(self) -> int:
        """Return total number of indexed vectors."""
        if not self.enabled or self._conn is None:
            return 0
        row = self._conn.execute("SELECT COUNT(*) FROM memory_vectors").fetchone()
        return int(row[0]) if row else 0

    def read_recent(self) -> list[dict[str, Any]]:
        if not self.recent_path.exists():
            return []
        items: list[dict[str, Any]] = []
        with self.recent_path.open("r", encoding="utf-8") as f:
            for line in f:
                line = line.strip()
                if not line:
                    continue
                try:
                    items.append(json.loads(line))
                except json.JSONDecodeError:
                    continue
        return items[-self.recent_buffer_size :]

    def read_summary(self) -> str:
        """"" if there is none or it cannot be read. It is read on every turn, so a file saved in another encoding must not cost the reply."""
        try:
            return self.summary_path.read_text(encoding="utf-8", errors="replace").strip()
        except OSError:
            return ""

    def retrieve(
        self, query: str, top_k: int | None = None, speaker_id: str | None = None, *, context: Sequence[str] = ()
    ) -> list[dict[str, Any]]:
        """Up to ``top_k`` entries for a query: facts by ``relevance``, facts linked to them, then old messages.

        Only what is similar enough is returned, so often there is nothing. Slash commands, their answers and what is in
        the recent buffer are left out. Only ``speaker_id``'s entries are searched; None searches everyone's.
        ``context``: what was said just before the query. It finds facts too, but those like the query itself come first.
        """
        if not self.enabled or self._conn is None or not query.strip():
            return []
        requested_k = top_k if top_k is not None else self.retrieval_top_k
        if requested_k <= 0 or self.vector_count() == 0:
            return []

        now = self._now()
        vectors = self._query_vectors(query)
        before = [third_person(text) for text in context if text.strip()]
        said_before = [
            (self._vector(text if text in self._vectors else text[-CONTEXT_MAX_CHARS:]), CONTEXT_WEIGHT) for text in before
        ]
        results = self._closest([*vectors, *said_before], "fact", requested_k, speaker_id, now)
        results += self._linked([item["id"] for item in results], min(MAX_LINKED, requested_k - len(results)), speaker_id)
        if len(results) < requested_k:
            recent = {item["id"] for item in self.read_recent() if isinstance(item.get("id"), int)}
            results += self._closest(vectors[:1], "turn", requested_k - len(results), speaker_id, now, recent)
        self._mark_retrieved([item["id"] for item in results], now)
        return results

    def _vector(self, text: str) -> bytes:
        """The last few are kept: a turn searches for facts and for episodes, and in the next turn this one's text is context."""
        vector = self._vectors.pop(text, None) or _serialize_vector(self.embed(text))
        self._vectors[text] = vector
        while len(self._vectors) > MAX_VECTORS_KEPT:
            del self._vectors[next(iter(self._vectors))]
        return vector

    def _query_vectors(self, query: str) -> list[tuple[bytes, float]]:
        """As it was said, and in the third person if that is something else, each with its weight."""
        return [(self._vector(text), 1.0) for text in dict.fromkeys((query, third_person(query)))]

    def _closest(
        self, vectors: Sequence[tuple[bytes, float]], kind: str, limit: int, speaker_id: str | None, now: datetime,
        excluded: Set[int] = frozenset(),
    ) -> list[dict[str, Any]]:
        """The best ``limit`` entries of a kind that are similar enough to one of ``vectors``, by ``relevance``.

        Each vector has a weight, which its similarities are multiplied with.
        """
        assert self._conn is not None
        is_turn = kind == "turn"
        min_similarity = MIN_SIMILARITY[kind]
        # Inside the search, not on its result: k counts only the entries that may be returned, so another
        # speaker's closer ones cannot crowd them out.
        only = "" if speaker_id is None else "AND speaker_id = ?"
        only += f" AND length(content) >= {MIN_TURN_CHARS} {_NOT_A_COMMAND}" if is_turn else ""
        k = min(limit * CANDIDATES_PER_RESULT + len(excluded), MAX_KNN)
        found: dict[int, dict[str, Any]] = {}
        for vector, weight in vectors:
            rows = self._conn.execute(
                f"""
                SELECT e.id, e.ts, e.role, e.kind, e.content, v.distance, e.importance
                FROM memory_vectors v
                JOIN memory_entries e ON e.id = v.entry_id
                WHERE v.embedding MATCH ? AND k = ?
                  AND v.entry_id IN (SELECT id FROM memory_entries WHERE superseded_by IS NULL AND kind = ? {only})
                ORDER BY v.distance
                """,
                (vector, k, kind, *([] if speaker_id is None else [speaker_id])),
            ).fetchall()
            for entry_id, ts, role, _kind, content, distance, importance in rows:
                similarity = weight * (1.0 - distance)
                if entry_id in excluded or similarity < min_similarity:
                    continue
                score = relevance(similarity, importance, ts, now)
                if entry_id in found and found[entry_id]["score"] >= score:
                    continue
                found[entry_id] = {
                    "id": entry_id, "ts": ts, "role": role, "kind": kind, "content": content, "distance": distance,
                    "score": score,
                }
        return sorted(found.values(), key=lambda item: (-item["score"], item["distance"]))[:limit]

    def _linked(self, ids: Sequence[int], limit: int, speaker_id: str | None) -> list[dict[str, Any]]:
        """Facts that the nightly pass linked to one of ``ids``, those of the first id first.

        A link to a fact that was replaced since leads to the one that stands for it now; one to a forgotten fact, nowhere.
        """
        assert self._conn is not None
        seen, found = set(ids), []
        for entry_id in ids:
            neighbours = self._conn.execute(
                "SELECT dst_id FROM relations WHERE src_id = ?1 UNION SELECT src_id FROM relations WHERE dst_id = ?1",
                (str(entry_id),),
            ).fetchall()
            for (neighbour,) in neighbours:
                if len(found) >= limit:
                    return found
                fact = self._current_fact(neighbour)
                if fact is None or fact["id"] in seen or speaker_id not in (None, fact.pop("speaker_id")):
                    continue
                seen.add(fact["id"])
                found.append(fact)
        return found

    def _current_fact(self, entry_id: str) -> dict[str, Any] | None:
        """The fact with this id, or the one that replaced it. None if it was forgotten or never existed."""
        assert self._conn is not None
        visited: set[str] = set()
        while entry_id not in visited:
            visited.add(entry_id)
            row = self._conn.execute(
                "SELECT id, ts, role, content, speaker_id, superseded_by FROM memory_entries "
                "WHERE CAST(id AS TEXT) = ? AND kind = 'fact'",
                (entry_id,),
            ).fetchone()
            if row is None:
                return None
            if row[5] is None:
                return {"id": row[0], "ts": row[1], "role": row[2], "kind": "fact", "content": row[3], "speaker_id": row[4]}
            entry_id = str(row[5])
        return None

    def _mark_retrieved(self, ids: Sequence[int], now: datetime) -> None:
        """One small write per search. It is only statistics, so a locked database must not cost the user the answer."""
        assert self._conn is not None
        try:
            with self._conn:
                self._conn.executemany(
                    "UPDATE memory_entries SET retrieve_count = COALESCE(retrieve_count, 0) + 1, last_retrieved = ? "
                    "WHERE id = ?",
                    [(now.isoformat(), entry_id) for entry_id in ids],
                )
        except sqlite3.OperationalError as exc:
            print(f"memory warning: could not note what was used ({exc})", file=sys.stderr)

    def _log_budget(self, layer_tokens: dict[str, int]) -> None:
        entry = {"ts": self._now_iso(), **layer_tokens}
        try:
            self.budget_log_path.parent.mkdir(parents=True, exist_ok=True)
            with self.budget_log_path.open("a", encoding="utf-8") as f:
                f.write(json.dumps(entry) + "\n")
        except Exception as exc:  # noqa: BLE001
            print(f"memory budget log warning: {exc}", file=sys.stderr)

    def get_context(
        self,
        query: str,
        system_prompt: str = "",
        speaker_id: str = OWNER,
        *,
        enforce_budget: bool = True,
    ) -> MemoryContext:
        """Assemble context with summary separated for system_instruction.

        Returns:
            ``system_extra``: rolling summary text (folded into ``system_instruction``).
            ``context_turns``: retrieved memory turn (if any), recent turns, and query.

        A guest gets their own retrieved entries only: the summary and the recent turns are the owner's.
        """
        context_turns: list[dict[str, str]] = []
        is_owner = speaker_id == OWNER
        summary = self.read_summary() if self.enabled and is_owner else ""
        retrieved = self.retrieve(query, speaker_id=speaker_id) if self.enabled else []
        recent = self.read_recent() if self.enabled and is_owner else []

        summary_block = f"[Memory Summary]\n{summary}" if summary else ""

        retrieved_block = ""
        if retrieved:
            lines = [f"- ({item['kind']}/{item['role']}) {item['content']}" for item in retrieved]
            retrieved_block = "[Retrieved Memory]\n" + "\n".join(lines)
            context_turns.append({"role": "user", "content": retrieved_block})

        recent_chars = 0
        for item in recent:
            role = item.get("role", "user")
            content = str(item.get("content", ""))
            recent_chars += len(content)
            context_turns.append({"role": role, "content": content})

        context_turns.append({"role": "user", "content": query})

        layer_tokens = {
            "system": _estimate_tokens(system_prompt),
            "summary": _estimate_tokens(summary_block),
            "retrieved": _estimate_tokens(retrieved_block),
            "recent": (recent_chars + 3) // 4 if recent_chars else 0,
            "query": _estimate_tokens(query),
        }
        layer_tokens["total"] = sum(layer_tokens.values())
        self._log_budget(layer_tokens)

        if enforce_budget and layer_tokens["total"] > self.max_prompt_tokens:
            raise MemoryBudgetExceeded(
                f"Assembled prompt ({layer_tokens['total']} tokens) exceeds "
                f"max_prompt_tokens ({self.max_prompt_tokens})."
            )

        return MemoryContext(
            system_extra=summary,
            context_turns=context_turns,
            layer_tokens=layer_tokens,
            retrieved=retrieved,
        )

    async def maybe_summarize(self, llm_callable: SummarizeCallable) -> bool:
        """Update memory/summary.md every ``summarize_every_n_turns`` turns, or sooner if the recent buffer holds fewer.

        The count goes up by two with each answer, so it can step over a multiple. If the model fails, the next answer tries again.
        """
        if not self.enabled or self.summarize_every_n_turns <= 0 or self._last_summarized_turn_count is None:
            return False

        every = max(1, min(self.summarize_every_n_turns, self.recent_buffer_size - 1))  # - 1: the turn that was stepped over
        count, last = self.turn_count(), self._last_summarized_turn_count
        if count // every <= last // every:
            return False

        existing_summary = (read_if_there(self.summary_path, errors="replace") or "").strip()  # one in use would be lost
        recent = self.read_recent()
        transcript = "\n".join(
            f"{item.get('role', 'user')}: {item.get('content', '')}" for item in recent
        )
        prompt = (
            "Update the rolling conversation summary concisely, preserving key facts.\n\n"
            f"Previous summary:\n{existing_summary or '(none)'}\n\n"
            f"Recent turns:\n{transcript}\n\n"
            "Return only the updated summary in concise Markdown."
        )
        self._last_summarized_turn_count = count  # now: the next answer may come before this one is done
        done = False
        try:
            if new_summary := (await llm_callable(prompt)).strip():
                self.summary_path.write_text(new_summary + "\n", encoding="utf-8")
                done = True
        finally:
            if not done:
                self._last_summarized_turn_count = last
        return done
