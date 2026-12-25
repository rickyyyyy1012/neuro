"""What Neuro has learned, as small files in ``memory/``. Written by ``core/features/``, read into the prompt by the brain::

    notes_to_self.md                 lessons about talking in general; in everybody's prompt
    relationships/<speaker_id>.md    how things are between Neuro and one speaker
    summaries/<speaker_id>.md        what a guest and Neuro talked about (the owner's is summary.md, next to the folder)
    summaries/<speaker_id>.jsonl     their messages since then, the owner's too, waiting to be summarised
    curiosity.json                   {speaker_id: [questions Neuro would like to ask]}
    reflections/                     the owner only, see core/features/reflection.py

Except for the notes, what is about one speaker is only ever shown to that speaker. All of it is used on the event loop.
"""

from __future__ import annotations

from collections.abc import Sequence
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
IMPRESSION = "Impression: "  # how a fact begins that Neuro concluded by herself
TURN_MAX_CHARS = 1000  # of one message that waits to be summarised
_SPEAKER_RE = re.compile(r"owner|[0-9]{1,20}")
_WORD_RE = re.compile(r"\w{4,}")


def valid_speaker(speaker_id: str) -> bool:
    """``owner`` or a Discord user id. It becomes a file name, and it comes from a client."""
    return _SPEAKER_RE.fullmatch(speaker_id) is not None


def is_asked(question: str, reply: str) -> bool:
    """Whether a reply asks (roughly) this question: it asks something, and shares half of its longer words."""
    if "?" not in reply:
        return False
    wanted = set(_WORD_RE.findall(question.lower()))
    return bool(wanted) and 2 * len(wanted & set(_WORD_RE.findall(reply.lower()))) >= len(wanted)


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


class Learned:
    def __init__(self, memory_dir: Path) -> None:
        self.dir = Path(memory_dir)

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

    def log_turn(self, speaker_id: str, text: str, reply: str) -> None:
        """Remember one exchange until it is summarised."""
        path = self._of("summaries", speaker_id, ".jsonl")
        path.parent.mkdir(parents=True, exist_ok=True)
        # ASCII only: ``splitlines`` also splits at characters such as U+2028, which JSON leaves as they are.
        line = json.dumps({"user": text[:TURN_MAX_CHARS], "neuro": reply[:TURN_MAX_CHARS]})
        with path.open("a", encoding="utf-8") as f:
            f.write(line + "\n")

    def waiting_speakers(self) -> list[str]:
        """The speakers with exchanges that are not summarised yet."""
        return sorted(p.stem for p in (self.dir / "summaries").glob("*.jsonl") if valid_speaker(p.stem))

    def waiting_turns(self, speaker_id: str) -> list[dict[str, str]]:
        """``[{"user", "neuro"}]``, oldest first. A damaged line stays in as an empty exchange, so the count is right."""
        try:
            lines = self._of("summaries", speaker_id, ".jsonl").read_text(encoding="utf-8", errors="replace").splitlines()
        except OSError:
            return []
        turns: list[dict[str, str]] = []
        for line in lines:
            try:
                raw = json.loads(line)
                turns.append({"user": str(raw["user"]), "neuro": str(raw["neuro"])})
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
        """Beyond ``MAX_LESSONS`` the oldest go."""
        kept = [lesson for lesson in self.lessons() if lesson not in dropped]
        kept += [lesson for lesson in new if lesson not in kept]
        _write(self.dir / "reflections" / "lessons.md", "".join(f"- {lesson}\n" for lesson in kept[-MAX_LESSONS:]))

    def write_reflection(self, day: str, text: str) -> None:
        """Add to the night's file. ``day`` is YYYY-MM-DD, from our own clock."""
        path = self.dir / "reflections" / f"{day}.md"
        before = path.read_text(encoding="utf-8") if path.exists() else f"# {day}\n\n"
        _write(path, before + text.strip() + "\n")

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
