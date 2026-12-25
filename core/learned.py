"""What Neuro has learned, as small files in ``memory/``. Written by ``core/features/``, read into the prompt by the brain::

    notes_to_self.md                 lessons about talking in general; in everybody's prompt
    relationships/<speaker_id>.md    how things are between Neuro and one speaker
    summaries/<speaker_id>.md        what a guest and Neuro talked about (the owner's is summary.md, next to the folder)
    summaries/<speaker_id>.jsonl     their messages since then, the owner's too, waiting to be summarised
    curiosity.json                   {speaker_id: [questions Neuro would like to ask]}
    reflections/                     the owner only, see core/features/reflection.py
    liked.json                       exchanges in which the owner liked her reply, see core/liked.py
    episodes.jsonl                   the owner only: one line per conversation, see core/features/episodes.py
    episodes_waiting.jsonl           the exchanges that no line of it covers yet

Except for the notes, what is about one speaker is only ever shown to that speaker. All of it is used on the event loop.
"""

from __future__ import annotations

from collections.abc import Collection, Sequence
import json
import os
from pathlib import Path
import re
from typing import Any

OWNER = "owner"  # as in core.memory, which imports this module

NOTES_MAX_LINES = 20
NOTES_MAX_CHARS = 2000
RELATIONSHIP_MAX_WORDS = 120
RELATIONSHIP_MAX_CHARS = 1000
SUMMARY_MAX_CHARS = 2000
MAX_QUESTIONS = 5  # per speaker
QUESTION_MAX_CHARS = 200
MAX_LESSONS = 12
LESSON_MAX_CHARS = 160
LESSON_STARTS = ("Do ", "Don't ", "Don\u2019t ")
MAX_LIKED = 20
IMPRESSION = "Impression: "  # how a fact begins that Neuro concluded by herself
TURN_MAX_CHARS = 1000  # of one message that waits to be summarised
_SPEAKER_RE = re.compile(r"owner|[0-9]{1,20}")
_WORD_RE = re.compile(r"\w{4,}")
_DO_RE = re.compile(r"(?:do not|don['’]t|do)\s+")


def valid_speaker(speaker_id: str) -> bool:
    """``owner`` or a Discord user id. It becomes a file name, and it comes from a client."""
    return _SPEAKER_RE.fullmatch(speaker_id) is not None


def is_asked(question: str, reply: str) -> bool:
    """Whether a reply asks (roughly) this question: it asks something, and shares half of its longer words."""
    if "?" not in reply:
        return False
    wanted = set(_WORD_RE.findall(question.lower()))
    return bool(wanted) and 2 * len(wanted & set(_WORD_RE.findall(reply.lower()))) >= len(wanted)


def read_lesson(raw: Any) -> str:
    """A lesson from the model on one line, "" if it is none. The sentence says itself which way it is meant: with a separate yes or no
    the model mixed the two up."""
    lesson = " ".join(raw.split()) if isinstance(raw, str) else ""
    return lesson if lesson.startswith(LESSON_STARTS) and len(lesson) <= LESSON_MAX_CHARS else ""


def _spoken(text: str) -> str:
    """Only the words, with a space around each, so that they can be found in another text whatever the punctuation."""
    words = re.findall(r"\w+", re.sub("['’]", "", text.casefold()))
    return f" {' '.join(words)} "


def read_correction(raw: Any, said: str) -> str:
    """The lesson in the model's ``correction``, "" if there is none, or if the words it goes back to are not in what was ``said``."""
    if not isinstance(raw, dict):
        return ""
    words = _spoken(str(raw.get("their_words") or ""))
    return read_lesson(raw.get("lesson")) if words.strip() and words in _spoken(said) else ""


def _about(lesson: str) -> str:
    """What a lesson is about, whichever way it is meant."""
    return _DO_RE.sub("", lesson.casefold(), count=1).rstrip(".")


def _write(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(path.name + ".tmp")
    tmp.write_text(text, encoding="utf-8")
    os.replace(tmp, path)


def _read(path: Path, limit: int) -> str:
    try:
        return path.read_text(encoding="utf-8", errors="replace").strip()[:limit]
    except OSError:
        return ""


def _json_lines(path: Path) -> list[dict[str, Any]]:
    """The objects in a file with one per line. A damaged line stays in as ``{}``, so that the numbers of the others are right."""
    try:
        lines = path.read_text(encoding="utf-8", errors="replace").splitlines()
    except OSError:
        return []
    found: list[dict[str, Any]] = []
    for line in lines:
        try:
            raw = json.loads(line)
        except ValueError:
            raw = None
        found.append(raw if isinstance(raw, dict) else {})
    return found


class Learned:
    def __init__(self, memory_dir: Path) -> None:
        self.dir = Path(memory_dir)
        self._episodes: tuple[tuple[int, int], list[dict[str, Any]]] | None = None  # the file's time and size, and what is in it

    def _of(self, folder: str, speaker_id: str, suffix: str = ".md") -> Path:
        if not valid_speaker(speaker_id):
            raise ValueError("not a speaker id")
        return self.dir / folder / f"{speaker_id}{suffix}"

    # --------------------------------------------------------------- notes

    def notes(self) -> str:
        return "\n".join(_read(self.dir / "notes_to_self.md", NOTES_MAX_CHARS).splitlines()[:NOTES_MAX_LINES])

    def write_notes(self, lines: Sequence[str]) -> None:
        """Replace the notes: one line each, the first ``NOTES_MAX_LINES``."""
        kept = [line for raw in lines if (line := " ".join(str(raw).split()).lstrip("- "))]
        _write(self.dir / "notes_to_self.md", "".join(f"- {line}\n" for line in kept[:NOTES_MAX_LINES]))

    def relationship(self, speaker_id: str) -> str:
        return _read(self._of("relationships", speaker_id), RELATIONSHIP_MAX_CHARS) if valid_speaker(speaker_id) else ""

    def write_relationship(self, speaker_id: str, note: str) -> None:
        _write(self._of("relationships", speaker_id), " ".join(note.split()[:RELATIONSHIP_MAX_WORDS]) + "\n")

    def relationship_speakers(self) -> list[str]:
        """Everybody there is a relationship note about."""
        return sorted(p.stem for p in (self.dir / "relationships").glob("*.md") if valid_speaker(p.stem))

    # ------------------------------------------------------------ summaries

    def _summary_path(self, speaker_id: str) -> Path:
        return self.dir / "summary.md" if speaker_id == OWNER else self._of("summaries", speaker_id)

    def summary(self, speaker_id: str) -> str:
        return _read(self._summary_path(speaker_id), SUMMARY_MAX_CHARS) if valid_speaker(speaker_id) else ""

    def log_turn(self, speaker_id: str, text: str, reply: str, at: str = "") -> None:
        """Remember one exchange until it is summarised. ``at``: when it was, in local time."""
        path = self._of("summaries", speaker_id, ".jsonl")
        path.parent.mkdir(parents=True, exist_ok=True)
        # ASCII only: ``splitlines`` also splits at characters such as U+2028, which JSON leaves as they are.
        line = json.dumps({**({"ts": at} if at else {}), "user": text[:TURN_MAX_CHARS], "neuro": reply[:TURN_MAX_CHARS]})
        with path.open("a", encoding="utf-8") as f:
            f.write(line + "\n")

    def waiting_speakers(self) -> list[str]:
        """The speakers with exchanges that are not summarised yet."""
        return sorted(p.stem for p in (self.dir / "summaries").glob("*.jsonl") if valid_speaker(p.stem))

    def waiting_turns(self, speaker_id: str) -> list[dict[str, str]]:
        """``[{"user", "neuro"}]``, with "ts" if it is known, oldest first. A damaged line stays in as an empty exchange, so the count is right."""
        try:
            lines = self._of("summaries", speaker_id, ".jsonl").read_text(encoding="utf-8", errors="replace").splitlines()
        except OSError:
            return []
        turns: list[dict[str, str]] = []
        for line in lines:
            try:
                raw = json.loads(line)
                turns.append({"user": str(raw["user"]), "neuro": str(raw["neuro"])} | ({"ts": str(raw["ts"])} if raw.get("ts") else {}))
            except (ValueError, KeyError, TypeError):
                turns.append({"user": "", "neuro": ""})
        return turns

    def write_summary(self, speaker_id: str, text: str, summarised: int) -> None:
        """Store a speaker's new summary and drop the first ``summarised`` waiting exchanges, which are in it now."""
        _write(self._summary_path(speaker_id), text.strip()[:SUMMARY_MAX_CHARS] + "\n")
        path = self._of("summaries", speaker_id, ".jsonl")
        rest = path.read_text(encoding="utf-8", errors="replace").splitlines(keepends=True)[summarised:]
        if rest:
            _write(path, "".join(rest))
        else:
            path.unlink(missing_ok=True)

    # --------------------------------------------------------- reflection

    @property
    def _pending(self) -> Path:
        return self.dir / "reflections" / "pending.jsonl"

    def log_for_reflection(self, text: str, reply: str, at: str) -> None:
        """Remember one exchange with the owner until the nightly reflection."""
        self._pending.parent.mkdir(parents=True, exist_ok=True)
        line = json.dumps({"ts": at, "user": text[:TURN_MAX_CHARS], "neuro": reply[:TURN_MAX_CHARS]})  # ASCII, as above
        with self._pending.open("a", encoding="utf-8") as f:
            f.write(line + "\n")

    def waiting_reflection(self) -> list[dict[str, str]]:
        """``[{"ts", "user", "neuro"}]``, oldest first. A damaged line stays in as an empty exchange, so the count is right."""
        try:
            lines = self._pending.read_text(encoding="utf-8", errors="replace").splitlines()
        except OSError:
            return []
        turns: list[dict[str, str]] = []
        for line in lines:
            try:
                raw = json.loads(line)
                turns.append({key: str(raw[key]) for key in ("ts", "user", "neuro")})
            except (ValueError, KeyError, TypeError):
                turns.append({"ts": "", "user": "", "neuro": ""})
        return turns

    def reflected(self, count: int) -> None:
        """Drop the first ``count`` waiting exchanges. What was said since stays."""
        try:
            rest = self._pending.read_text(encoding="utf-8", errors="replace").splitlines(keepends=True)[count:]
        except FileNotFoundError:
            return
        if rest:
            _write(self._pending, "".join(rest))
        else:
            self._pending.unlink(missing_ok=True)

    def lessons(self) -> list[str]:
        """What works with the owner and what does not, the oldest first."""
        lines = _read(self.dir / "reflections" / "lessons.md", MAX_LESSONS * (LESSON_MAX_CHARS + 20)).splitlines()
        return [line for raw in lines if (line := " ".join(raw.split()).removeprefix("- "))][-MAX_LESSONS:]

    def change_lessons(self, new: Sequence[str], dropped: Sequence[str]) -> None:
        """A new one takes the place of an old one that says the same or the opposite. Beyond ``MAX_LESSONS`` the oldest go."""
        again = {_about(lesson) for lesson in new}
        kept = [lesson for lesson in self.lessons() if lesson not in dropped and _about(lesson) not in again]
        kept += dict.fromkeys(new)
        _write(self.dir / "reflections" / "lessons.md", "".join(f"- {lesson}\n" for lesson in kept[-MAX_LESSONS:]))

    def write_reflection(self, day: str, text: str) -> None:
        """Add to the night's file. ``day`` is YYYY-MM-DD, from our own clock."""
        path = self.dir / "reflections" / f"{day}.md"
        before = path.read_text(encoding="utf-8") if path.exists() else f"# {day}\n\n"
        _write(path, before + text.strip() + "\n")

    # -------------------------------------------------------------- liked

    def liked(self) -> list[dict[str, str]]:
        """``[{"ts", "personality", "user", "neuro"}]``, the newest first. What is damaged is left out."""
        try:
            raw: Any = json.loads((self.dir / "liked.json").read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return []
        keys = ("ts", "personality", "user", "neuro")
        return [
            {key: item[key] for key in keys} for item in (raw if isinstance(raw, list) else [])
            if isinstance(item, dict) and all(isinstance(item.get(key), str) for key in keys)
        ]

    def like(self, exchange: dict[str, str], *, good: bool) -> None:
        """Keep this exchange as the newest of at most ``MAX_LIKED``, or with ``good`` False keep it no longer."""
        before = self.liked()
        others = [item for item in before if item["ts"] != exchange["ts"]]
        if good or len(others) < len(before):
            kept = [exchange, *others][:MAX_LIKED] if good else others
            _write(self.dir / "liked.json", json.dumps(kept, ensure_ascii=False, indent=1))

    # ----------------------------------------------------------- episodes

    @property
    def episodes_path(self) -> Path:
        return self.dir / "episodes.jsonl"

    @property
    def _waiting_path(self) -> Path:
        return self.dir / "episodes_waiting.jsonl"

    def log_exchange(self, chat_id: str, text: str, reply: str, at: str) -> None:
        """Remember one exchange with the owner until its conversation is over."""
        line = json.dumps({"ts": at, "chat_id": chat_id, "user": text[:TURN_MAX_CHARS], "neuro": reply[:TURN_MAX_CHARS]})
        with self._waiting_path.open("a", encoding="utf-8") as f:
            f.write(line + "\n")

    def waiting_exchanges(self) -> list[dict[str, Any]]:
        """``[{"ts", "chat_id", "user", "neuro"}]`` as they were written; ``{}`` for a damaged line."""
        return _json_lines(self._waiting_path)

    def replace_waiting(self, exchanges: Sequence[dict[str, Any]]) -> None:
        _write(self._waiting_path, "".join(json.dumps(item) + "\n" for item in exchanges))

    def drop_waiting(self, numbers: Collection[int]) -> None:
        """Drop these exchanges, by their place in ``waiting_exchanges``. What was said since stays."""
        self.replace_waiting([item for n, item in enumerate(self.waiting_exchanges()) if n not in numbers and item])

    def episodes(self) -> list[dict[str, Any]]:
        """Every line of the file, oldest first. Not to be changed: it is read again only when the file has changed."""
        try:
            stat = self.episodes_path.stat()
        except OSError:
            return []
        stamp = (stat.st_mtime_ns, stat.st_size)
        if self._episodes is None or self._episodes[0] != stamp:
            self._episodes = (stamp, [item for item in _json_lines(self.episodes_path) if item])
        return self._episodes[1]

    def add_episode(self, episode: dict[str, Any]) -> None:
        """Append one line, in one write. If the last one was cut off, by a power cut say, this one still gets a line of its own."""
        with self.episodes_path.open("ab+") as f:
            if f.tell():
                f.seek(-1, os.SEEK_END)
                torn = f.read(1) != b"\n"
            else:
                torn = False
            f.write(b"\n" * torn + json.dumps(episode).encode("ascii") + b"\n")

    # ------------------------------------------------------------ curiosity

    def curiosity(self) -> dict[str, list[str]]:
        try:
            raw: Any = json.loads((self.dir / "curiosity.json").read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return {}
        if not isinstance(raw, dict):
            return {}
        return {str(k): [str(q) for q in v] for k, v in raw.items() if isinstance(v, list) and valid_speaker(str(k))}

    def write_curiosity(self, questions: dict[str, list[str]]) -> None:
        """Replace all questions. Each is one line; the first ``MAX_QUESTIONS`` of a speaker are kept."""
        cleaned = {
            speaker: kept[:MAX_QUESTIONS]
            for speaker, asked in questions.items()
            if valid_speaker(speaker) and (kept := [q for raw in asked if (q := " ".join(raw.split())[:QUESTION_MAX_CHARS])])
        }
        _write(self.dir / "curiosity.json", json.dumps(cleaned, ensure_ascii=False, indent=1))

    def next_question(self, speaker_id: str) -> str:
        return next(iter(self.curiosity().get(speaker_id, [])), "")

    def answered(self, speaker_id: str, reply: str) -> None:
        """After a reply: forget the question that was offered if Neuro asked it."""
        questions = self.curiosity()
        mine = questions.get(speaker_id, [])
        if mine and is_asked(mine[0], reply):
            questions[speaker_id] = mine[1:]
            self.write_curiosity(questions)
