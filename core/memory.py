"""Three-layer local memory store for neuro-chat.

Layers:
  1. Recent buffer: last N verbatim turns in ``memory/recent.jsonl``.
  2. Rolling summary: ``memory/summary.md``, updated every M turns.
  3. Semantic retrieval: ``memory/vectors.db`` using ``sqlite-vec`` + local MiniLM
     embeddings from ``fastembed`` (ONNX, no torch, zero API calls).

An entry's worth in a search is similarity x importance x freshness (``relevance``). The nightly pass
(``core/features/consolidation.py``) sets the importance, and marks an entry that another one replaces with
``superseded_by``: such an entry stays in the database but is not found any more.

Every entry in ``vectors.db`` belongs to one speaker: ``OWNER``, or a guest's Discord user id. The
recent buffer and the summary are made from the owner's terminal chats only.
"""

from __future__ import annotations

from collections.abc import Awaitable, Callable, Sequence
from dataclasses import dataclass
from datetime import datetime, timezone
import json
from pathlib import Path
import sqlite3
import struct
import sys
import threading
from typing import Any

from core.config import AppConfig
from core.learned import Learned

DEFAULT_EMBEDDING_DIM = 384
DEFAULT_IMPORTANCE = 1.5  # of 1 to 5
FRESHNESS_PER_DAY = 0.97
CANDIDATES_PER_RESULT = 8  # how many of the closest entries are ranked for each one returned
MAX_KNN = 4096  # sqlite-vec's limit for k
LEARNING_COLUMNS = {
    "importance": f"REAL DEFAULT {DEFAULT_IMPORTANCE}",
    "last_retrieved": "TEXT",
    "retrieve_count": "INTEGER DEFAULT 0",
    "superseded_by": "TEXT",  # id of the entry that replaces this one
    "topics": "TEXT",  # JSON array
    "category": "TEXT",
    "consolidated_at": "TEXT",
}
OWNER = "owner"  # speaker_id of the owner, wherever they talk from

Embedder = Callable[[str], Sequence[float]]
SummarizeCallable = Callable[[str], Awaitable[str]]


class MemoryBudgetExceeded(RuntimeError):
    """Raised when assembled memory + system + query exceeds max_prompt_tokens."""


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


def _add_learning(conn: sqlite3.Connection, backup_path: Path) -> None:
    """Upgrade a database from before the nightly pass: ``LEARNING_COLUMNS`` and the ``relations`` table.

    Like ``_add_speakers``: a copy first, all or nothing, and an older version of the app can still use the result.
    """
    has_relations = "SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = 'relations'"
    if LEARNING_COLUMNS.keys() <= _columns(conn) and conn.execute(has_relations).fetchone():
        return
    if _entry_count(conn):
        backup = sqlite3.connect(str(backup_path))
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


def relevance(distance: float, importance: float | None, seen_at: str | None, now: datetime) -> float:
    """What an entry is worth in a search. ``seen_at`` is when it was last used, or else made."""
    try:
        seen = datetime.fromisoformat(str(seen_at))
        seen = seen if seen.tzinfo is not None else seen.replace(tzinfo=timezone.utc)
        days = max(0.0, (now - seen).total_seconds() / 86400)
    except ValueError:
        days = 0.0
    weight = DEFAULT_IMPORTANCE if importance is None else float(importance)
    return max(0.0, 1.0 - distance) * weight * FRESHNESS_PER_DAY**days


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
        self._last_summarized_turn_count: int = 0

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
        import sqlite_vec

        conn = sqlite3.connect(str(self.vectors_path))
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
        _add_learning(conn, self.vectors_path.with_name(self.vectors_path.name + ".pre-consolidation.bak"))
        conn.execute(
            f"""
            CREATE VIRTUAL TABLE IF NOT EXISTS memory_vectors USING vec0(
                entry_id INTEGER PRIMARY KEY,
                embedding FLOAT[{self._embedding_dim}] distance_metric=cosine
            )
            """
        )
        conn.commit()
        self._conn = conn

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

    def _store_entry(self, role: str, content: str, kind: str, speaker_id: str = OWNER) -> int:
        if not self.enabled or self._conn is None:
            return -1

        vec = self.embed(content)  # before the INSERT: if it fails, no entry without a vector may stay behind
        ts = self._now_iso()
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
        if not self.summary_path.exists():
            return ""
        return self.summary_path.read_text(encoding="utf-8").strip()

    def retrieve(
        self, query: str, top_k: int | None = None, speaker_id: str | None = None
    ) -> list[dict[str, Any]]:
        """Retrieve the top-k entries for a query, by ``relevance``, that are not already in the recent buffer.

        What is returned counts as used now, which keeps it fresh. Only ``speaker_id``'s entries are searched; None searches everyone's.
        """
        if not self.enabled or self._conn is None or not query.strip():
            return []
        total = self.vector_count()
        if total == 0:
            return []

        requested_k = top_k if top_k is not None else self.retrieval_top_k
        if requested_k <= 0:
            return []

        recent_ids = {
            int(item["id"])
            for item in self.read_recent()
            if "id" in item and isinstance(item["id"], int)
        }
        # Enough candidates to rank, and to still return up to requested_k after excluding recent turns.
        fetch_k = min(total, requested_k * CANDIDATES_PER_RESULT + len(recent_ids), MAX_KNN)
        embed = self._ensure_embedder()
        qvec = _serialize_vector(embed(query))

        # Inside the search, not on its result: k counts only this speaker's entries, so another
        # speaker's closer ones cannot crowd them out.
        only = "" if speaker_id is None else "AND speaker_id = ?"
        rows = self._conn.execute(
            f"""
            SELECT e.id, e.ts, e.role, e.kind, e.content, v.distance, e.importance, e.last_retrieved
            FROM memory_vectors v
            JOIN memory_entries e ON e.id = v.entry_id
            WHERE v.embedding MATCH ? AND k = ?
              AND v.entry_id IN (SELECT id FROM memory_entries WHERE superseded_by IS NULL {only})
            ORDER BY v.distance
            """,
            (qvec, fetch_k, *([] if speaker_id is None else [speaker_id])),
        ).fetchall()

        now = self._now()
        results: list[dict[str, Any]] = []
        for r in rows:
            entry_id = int(r[0])
            kind = str(r[3])
            if kind == "turn" and entry_id in recent_ids:
                continue
            results.append(
                {
                    "id": entry_id,
                    "ts": r[1],
                    "role": r[2],
                    "kind": kind,
                    "content": r[4],
                    "distance": float(r[5]),
                    "score": relevance(float(r[5]), r[6], r[7] or r[1], now),
                }
            )
        results.sort(key=lambda item: item["score"], reverse=True)  # stable: a tie goes to the closer one
        del results[requested_k:]
        self._mark_retrieved([item["id"] for item in results], now)
        return results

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
        """Update memory/summary.md every ``summarize_every_n_turns`` turns."""
        if not self.enabled or self.summarize_every_n_turns <= 0:
            return False

        count = self.turn_count()
        if count == 0 or count == self._last_summarized_turn_count:
            return False
        if count % self.summarize_every_n_turns != 0:
            return False

        existing_summary = self.read_summary()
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
        new_summary = (await llm_callable(prompt)).strip()
        if not new_summary:
            return False

        self.summary_path.write_text(new_summary + "\n", encoding="utf-8")
        self._last_summarized_turn_count = count
        return True
