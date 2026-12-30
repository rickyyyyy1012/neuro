"""What Neuro has learned, as small files in ``memory/``. Written by ``core/features/``, read into the prompt by the brain::

    notes_to_self.md                 lessons about talking in general; in everybody's prompt
    relationships/<speaker_id>.md    how things are between Neuro and one speaker
    summaries/<speaker_id>.md        what a guest and Neuro talked about (the owner's is summary.md, next to the folder)
    summaries/<speaker_id>.jsonl     their messages since then, the owner's too, waiting to be summarised
    curiosity.json                   {speaker_id: [questions Neuro would like to ask]}
    curiosity_offers.json            how often each was in the prompt, and since when there is it
    reflections/                     the owner only, see core/features/reflection.py
    episodes.jsonl                   the owner only: one line per conversation, see core/features/episodes.py
    episodes_waiting.jsonl           the exchanges that no line of it covers yet

Except for the notes, what is about one speaker is only ever shown to that speaker. All of it is used on the event loop.

A file that is in use for a moment is not an empty one. Whatever is read to write it back, changed, raises OSError then, and nothing is
written: the caller tries again later. So do ``waiting_*``, and the methods with ``strict``, for a job that writes what a model made of the
old text. Without it they are for a prompt or a page, which go on without that file.
"""

from __future__ import annotations

from collections.abc import Collection, Sequence
from datetime import date
import json
import os
from pathlib import Path
import re
from typing import Any

from core.files import read_if_there, replace_text, while_in_use

OWNER = "owner"  # as in core.memory, which imports this module

NOTES_MAX_LINES = 20
NOTES_MAX_CHARS = 2000
RELATIONSHIP_MAX_WORDS = 120
RELATIONSHIP_MAX_CHARS = 1000
SUMMARY_MAX_CHARS = 2000
SUMMARY_SINCE_MAX_CHARS = 1000  # of a second part, see core/features/guest_summary.py
MAX_QUESTIONS = 5  # per speaker
QUESTION_MAX_CHARS = 200
MAX_OFFERS = 15  # turns that a question was in the prompt of. If Neuro has not asked it by then, it never fits
QUESTION_MAX_DAYS = 30
MAX_LESSONS = 12
LESSON_MAX_CHARS = 160
LESSONS_FILE_MAX_CHARS = 20_000  # it may be edited by hand, and what is cut off here would be gone with the next change
SAID = "[you said] "  # in front of a lesson in the file that the owner gave her outright. The nightly pass may not touch those
LESSON_STARTS = ("Do ", "Don't ", "Don\u2019t ")
IMPRESSION = "Impression: "  # how a fact begins that Neuro concluded by herself
TURN_MAX_CHARS = 1000  # of one message that waits to be summarised
_SPEAKER_RE = re.compile(r"owner|[0-9]{1,20}")
_WORD_RE = re.compile(r"\w{4,}")
_BULLET_RE = re.compile(r"\ufeff?\s*(?:[-*+\u2022]\s*|\d+[.)](?=[\s\[])\s*)?")  # a line written by hand; some editors begin the file with a BOM
_SAID_RE = re.compile(r"\[\s*you said\s*:?\s*\]\s*:?\s*", re.IGNORECASE)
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


def _newest_lessons(lessons: Sequence[tuple[str, bool]]) -> list[tuple[str, bool]]:
    """At most ``MAX_LESSONS``, in the same order: what the owner said, then the newest of the others."""
    ranked = sorted(range(len(lessons)), key=lambda n: (lessons[n][1], n), reverse=True)[:MAX_LESSONS]
    return [lessons[n] for n in sorted(ranked)]


def _text(path: Path) -> str:
    """The whole file, "" if there is none. OSError if it is there and cannot be read."""
    return read_if_there(path, errors="replace") or ""


def _read(path: Path, limit: int, strict: bool = False) -> str:
    try:
        return (_text(path) if strict else path.read_text(encoding="utf-8", errors="replace")).strip()[:limit]
    except OSError:
        if strict:
            raise
        return ""


def _json_lines(path: Path) -> list[dict[str, Any]]:
    """The objects in a file with one per line. A damaged line stays in as ``{}``, so that the numbers of the others are right."""
    found: list[dict[str, Any]] = []
    for line in _text(path).splitlines():
        try:
            raw = json.loads(line)
        except ValueError:
            raw = None
        found.append(raw if isinstance(raw, dict) else {})
    return found


def _json_object(path: Path, strict: bool) -> dict[str, Any]:
    """``{}`` if there is no such file or it is damaged; without ``strict`` also if it cannot be read now."""
    try:
        raw: Any = json.loads(_text(path) if strict else path.read_text(encoding="utf-8", errors="replace"))
    except ValueError:
        return {}
    except OSError:
        if strict:
            raise
        return {}
    return raw if isinstance(raw, dict) else {}


def _append(path: Path, line: str) -> None:
    """One line, in one write. If the last one was cut off, by a power cut say, this one still gets a line of its own."""
    with path.open("ab+") as f:
        torn = False
        if f.seek(0, os.SEEK_END):
            f.seek(-1, os.SEEK_END)
            torn = f.read(1) != b"\n"
        f.write(b"\n" * torn + line.encode("utf-8") + b"\n")


def _without(path: Path, numbers: Collection[int]) -> list[str]:
    """The lines of a file, whole, without those with these numbers."""
    return [line for n, line in enumerate(_text(path).splitlines(keepends=True)) if n not in numbers]


def _put_back(path: Path, lines: Sequence[str]) -> None:
    if lines:
        replace_text(path, "".join(lines))
    else:
        while_in_use(lambda: path.unlink(missing_ok=True))


class Learned:
    def __init__(self, memory_dir: Path) -> None:
        self.dir = Path(memory_dir)
        self._offered: dict[str, str] = {}  # speaker -> the question that is in their prompt now
        self._episodes: tuple[tuple[int, int], list[dict[str, Any]]] | None = None  # the file's time and size, and what is in it

    def _of(self, folder: str, speaker_id: str, suffix: str = ".md") -> Path:
        if not valid_speaker(speaker_id):
            raise ValueError("not a speaker id")
        return self.dir / folder / f"{speaker_id}{suffix}"

    # --------------------------------------------------------------- notes

    def notes(self, *, strict: bool = False) -> str:
        return "\n".join(_read(self.dir / "notes_to_self.md", NOTES_MAX_CHARS, strict).splitlines()[:NOTES_MAX_LINES])

    def write_notes(self, lines: Sequence[str]) -> None:
        """Replace the notes: one line each, the first ``NOTES_MAX_LINES``."""
        kept = [line for raw in lines if (line := " ".join(str(raw).split()).lstrip("- "))]
        replace_text(self.dir / "notes_to_self.md", "".join(f"- {line}\n" for line in kept[:NOTES_MAX_LINES]))

    def relationship(self, speaker_id: str, *, strict: bool = False) -> str:
        return _read(self._of("relationships", speaker_id), RELATIONSHIP_MAX_CHARS, strict) if valid_speaker(speaker_id) else ""

    def write_relationship(self, speaker_id: str, note: str) -> None:
        replace_text(self._of("relationships", speaker_id), " ".join(note.split()[:RELATIONSHIP_MAX_WORDS]) + "\n")

    def relationship_speakers(self) -> list[str]:
        """Everybody there is a relationship note about."""
        return sorted(p.stem for p in (self.dir / "relationships").glob("*.md") if valid_speaker(p.stem))

    # ------------------------------------------------------------ summaries

    def _summary_path(self, speaker_id: str) -> Path:
        return self.dir / "summary.md" if speaker_id == OWNER else self._of("summaries", speaker_id)

    def summary(self, speaker_id: str, *, strict: bool = False) -> str:
        limit = SUMMARY_MAX_CHARS + SUMMARY_SINCE_MAX_CHARS
        return _read(self._summary_path(speaker_id), limit, strict) if valid_speaker(speaker_id) else ""

    def log_turn(self, speaker_id: str, text: str, reply: str, at: str = "") -> None:
        """Remember one exchange until it is summarised. ``at``: when it was, in local time."""
        path = self._of("summaries", speaker_id, ".jsonl")
        path.parent.mkdir(parents=True, exist_ok=True)
        # ASCII only: ``splitlines`` also splits at characters such as U+2028, which JSON leaves as they are.
        line = json.dumps({**({"ts": at} if at else {}), "user": text[:TURN_MAX_CHARS], "neuro": reply[:TURN_MAX_CHARS]})
        _append(path, line)

    def waiting_speakers(self) -> list[str]:
        """The speakers with exchanges that are not summarised yet."""
        return sorted(p.stem for p in (self.dir / "summaries").glob("*.jsonl") if valid_speaker(p.stem))

    def waiting_turns(self, speaker_id: str) -> list[dict[str, str]]:
        """``[{"user", "neuro"}]``, with "ts" if it is known, oldest first. A damaged line stays in as an empty exchange, so the count is right."""
        turns: list[dict[str, str]] = []
        for line in _text(self._of("summaries", speaker_id, ".jsonl")).splitlines():
            try:
                raw = json.loads(line)
                turns.append({"user": str(raw["user"]), "neuro": str(raw["neuro"])} | ({"ts": str(raw["ts"])} if raw.get("ts") else {}))
            except (ValueError, KeyError, TypeError):
                turns.append({"user": "", "neuro": ""})
        return turns

    def write_summary(self, speaker_id: str, text: str, summarised: int | Collection[int]) -> None:
        """Store a speaker's new summary and drop the waiting exchanges that are in it now: the first so many, or these numbers."""
        numbers = range(summarised) if isinstance(summarised, int) else summarised
        path = self._of("summaries", speaker_id, ".jsonl")
        rest = _without(path, numbers)  # first: if it cannot be read, nothing has changed
        replace_text(self._summary_path(speaker_id), text.strip()[:SUMMARY_MAX_CHARS + SUMMARY_SINCE_MAX_CHARS] + "\n")
        _put_back(path, rest)

    def drop_turns(self, speaker_id: str, numbers: Collection[int]) -> None:
        """Drop these exchanges, by their place in ``waiting_turns``, although they are in no summary."""
        path = self._of("summaries", speaker_id, ".jsonl")
        _put_back(path, _without(path, numbers))

    # --------------------------------------------------------- reflection

    @property
    def _pending(self) -> Path:
        return self.dir / "reflections" / "pending.jsonl"

    def log_for_reflection(self, text: str, reply: str, at: str) -> None:
        """Remember one exchange with the owner until the nightly reflection."""
        self._pending.parent.mkdir(parents=True, exist_ok=True)
        line = json.dumps({"ts": at, "user": text[:TURN_MAX_CHARS], "neuro": reply[:TURN_MAX_CHARS]})  # ASCII, as above
        _append(self._pending, line)

    def waiting_reflection(self) -> list[dict[str, str]]:
        """``[{"ts", "user", "neuro"}]``, oldest first. A damaged line stays in as an empty exchange, so the count is right."""
        turns: list[dict[str, str]] = []
        for line in _text(self._pending).splitlines():
            try:
                raw = json.loads(line)
                turns.append({key: str(raw[key]) for key in ("ts", "user", "neuro")})
            except (ValueError, KeyError, TypeError):
                turns.append({"ts": "", "user": "", "neuro": ""})
        return turns

    def reflected(self, count: int) -> None:
        """Drop the first ``count`` waiting exchanges. What was said since stays."""
        _put_back(self._pending, _without(self._pending, range(count)))

    def postpone_reflection(self, count: int) -> None:
        """Put the first ``count`` waiting exchanges behind the others."""
        lines = _text(self._pending).splitlines()
        replace_text(self._pending, "".join(f"{line}\n" for line in (*lines[count:], *lines[:count])))

    def _marked_lessons(self, strict: bool = False) -> list[tuple[str, bool]]:
        """Each lesson, and whether the owner said it. A line without the mark is one of her own conclusions."""
        lines = _read(self.dir / "reflections" / "lessons.md", LESSONS_FILE_MAX_CHARS, strict).splitlines()
        found = []
        for raw in lines:
            line = _BULLET_RE.sub("", " ".join(raw.split()), count=1)
            text = _SAID_RE.sub("", line, count=1) if (said := _SAID_RE.match(line) is not None) else line
            if text:
                found.append((text, said))
        return _newest_lessons(found)

    def lessons(self, *, strict: bool = False) -> list[str]:
        """What works with the owner and what does not, the oldest first."""
        return [text for text, _said in self._marked_lessons(strict)]

    def corrections(self, *, strict: bool = False) -> list[str]:
        """Those of the lessons that the owner said outright."""
        return [text for text, said in self._marked_lessons(strict) if said]

    def change_lessons(self, new: Sequence[str], dropped: Sequence[str], *, inferred: bool = False) -> None:
        """A new one takes the place of an old one that says the same or the opposite. Beyond ``MAX_LESSONS`` the oldest go.

        Without ``inferred`` it is the owner who says so. What she only concluded herself never removes, reverses or crowds out what they said.
        """
        old = self._marked_lessons(strict=True)
        if inferred:
            firm = {_about(text) for text, said in old if said}
            new = [lesson for lesson in new if _about(lesson) not in firm]
        again = {_about(lesson) for lesson in new}
        kept = [
            (text, said) for text, said in old
            if (said and inferred) or (text not in dropped and _about(text) not in again)
        ]
        kept += [(lesson, not inferred) for lesson in dict.fromkeys(new)]
        lines = [f"- {SAID if said else ''}{text}\n" for text, said in _newest_lessons(kept)]
        replace_text(self.dir / "reflections" / "lessons.md", "".join(lines))

    def write_reflection(self, day: str, text: str) -> None:
        """Add to the night's file. ``day`` is YYYY-MM-DD, from our own clock."""
        path = self.dir / "reflections" / f"{day}.md"
        replace_text(path, (_text(path) or f"# {day}\n\n") + text.strip() + "\n")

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
        _append(self._waiting_path, line)

    def waiting_exchanges(self) -> list[dict[str, Any]]:
        """``[{"ts", "chat_id", "user", "neuro"}]`` as they were written; ``{}`` for a damaged line."""
        return _json_lines(self._waiting_path)

    def replace_waiting(self, exchanges: Sequence[dict[str, Any]]) -> None:
        replace_text(self._waiting_path, "".join(json.dumps(item) + "\n" for item in exchanges))

    def drop_waiting(self, numbers: Collection[int]) -> None:
        """Drop these exchanges, by their place in ``waiting_exchanges``. What was said since stays."""
        self.replace_waiting([item for n, item in enumerate(self.waiting_exchanges()) if n not in numbers and item])

    def episodes(self, *, strict: bool = False) -> list[dict[str, Any]]:
        """Every line of the file, oldest first. Not to be changed: it is read again only when the file has changed.

        If it cannot be read now, these are the ones of the last time.
        """
        try:
            stat = self.episodes_path.stat()
            stamp = (stat.st_mtime_ns, stat.st_size)
            if self._episodes is None or self._episodes[0] != stamp:
                self._episodes = (stamp, [item for item in _json_lines(self.episodes_path) if item])
        except FileNotFoundError:
            return []
        except OSError:
            if strict:
                raise
            return self._episodes[1] if self._episodes else []
        return self._episodes[1]

    def add_episode(self, episode: dict[str, Any]) -> None:
        _append(self.episodes_path, json.dumps(episode))

    # ------------------------------------------------------------ curiosity

    def curiosity(self, *, strict: bool = False) -> dict[str, list[str]]:
        raw = _json_object(self.dir / "curiosity.json", strict)
        return {str(k): [str(q) for q in v] for k, v in raw.items() if isinstance(v, list) and valid_speaker(str(k))}

    def write_curiosity(self, questions: dict[str, list[str]]) -> None:
        """Replace all questions. Each is one line; the first ``MAX_QUESTIONS`` of a speaker are kept."""
        cleaned = {
            speaker: kept[:MAX_QUESTIONS]
            for speaker, asked in questions.items()
            if valid_speaker(speaker) and (kept := [q for raw in asked if (q := " ".join(raw.split())[:QUESTION_MAX_CHARS])])
        }
        replace_text(self.dir / "curiosity.json", json.dumps(cleaned, ensure_ascii=False, indent=1))

    def _question_offers(self, strict: bool = False) -> dict[str, dict[str, dict[str, Any]]]:
        """``{speaker: {question: {"offers", "last", "since"}}}``. ``last`` counts up, so the lowest was offered longest ago."""
        found: dict[str, dict[str, dict[str, Any]]] = {}
        for speaker, questions in _json_object(self.dir / "curiosity_offers.json", strict).items():
            for question, noted in questions.items() if isinstance(questions, dict) else ():
                if isinstance(noted, dict):
                    offers, last = (noted[k] if type(noted.get(k)) is int else 0 for k in ("offers", "last"))
                    found.setdefault(speaker, {})[question] = {"offers": offers, "last": last, "since": str(noted.get("since", ""))}
        return found

    def _write_offers(self, offers: dict[str, dict[str, dict[str, Any]]]) -> None:
        """Only for the questions that are still there."""
        now = self.curiosity(strict=True)
        kept = {who: {q: noted for q, noted in mine.items() if q in now.get(who, ())} for who, mine in offers.items()}
        replace_text(self.dir / "curiosity_offers.json", json.dumps({who: mine for who, mine in kept.items() if mine}, ensure_ascii=False))

    def next_question(self, speaker_id: str) -> str:
        """The one that was offered longest ago, so that they take turns."""
        mine = self.curiosity().get(speaker_id, [])
        offers = self._question_offers().get(speaker_id, {}) if len(mine) > 1 else {}
        question = min(mine, key=lambda q: offers.get(q, {}).get("last", 0), default="")
        self._offered[speaker_id] = question
        return question

    def answered(self, speaker_id: str, reply: str) -> None:
        """After a reply: forget what Neuro asked, also if that question was offered some turns ago, and the one offered too often."""
        offered = self._offered.pop(speaker_id, "")
        questions = self.curiosity(strict=True)
        mine = questions.get(speaker_id, [])
        if not mine:
            return
        left = [question for question in mine if not is_asked(question, reply)]
        if offered in left:
            offers = self._question_offers(strict=True)
            noted = offers.setdefault(speaker_id, {}).setdefault(offered, {"offers": 0, "last": 0, "since": ""})
            noted["offers"] += 1
            noted["last"] = 1 + max(other["last"] for other in offers[speaker_id].values())
            if noted["offers"] >= MAX_OFFERS:
                left.remove(offered)
            self._write_offers(offers)
        if left != mine:
            questions[speaker_id] = left
            self.write_curiosity(questions)

    def expire_questions(self, today: date) -> None:
        """Drop the questions that are there for too long, and note since when the others are."""
        questions, offers = self.curiosity(strict=True), self._question_offers(strict=True)
        if not questions:
            return
        for speaker, mine in questions.items():
            noted = offers.setdefault(speaker, {})
            for question in list(mine):
                about = noted.setdefault(question, {"offers": 0, "last": 0, "since": ""})
                try:
                    days = (today - date.fromisoformat(about["since"])).days
                except ValueError:
                    days = -1
                if days < 0:  # new, or the clock was wrong
                    about["since"] = today.isoformat()
                elif days > QUESTION_MAX_DAYS:
                    mine.remove(question)
        self.write_curiosity(questions)
        self._write_offers(offers)

    def most_offered(self, speaker_id: str, questions: Sequence[str]) -> str:
        """The one of ``questions`` that was in the prompt most often without being asked; the first of them if several were."""
        offers = self._question_offers(strict=True).get(speaker_id, {})
        return max(questions, key=lambda question: offers.get(question, {}).get("offers", 0))
