"""Offline tests for core.brain, core.persona and GeminiProvider.generate_json."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
import json
from pathlib import Path
import re
from types import SimpleNamespace
from typing import Any
from unittest.mock import MagicMock

from google.genai import types
import pytest

from core.brain import (
    HISTORY_TURNS,
    MEMORY_HEADER,
    BrainValidationError,
    CompanionBrain,
    build_contents,
    build_schema,
    enforce_cues,
    last_openers,
    last_reply_at,
    parse_and_validate,
    speaker_key,
    worn_phrases,
)
from core.config import AppConfig, CompanionSection, MemorySection, ModelSection
from core.history import ChatHistory
from core.memory import MemoryStore
from core.mood import MoodState
from core.persona import COMPANION_SYSTEM_PROMPT, build_system_instruction
from providers.gemini import GeminiProvider, GeminiRateLimitError

NOW = datetime(2026, 12, 20, 21, 15, tzinfo=timezone.utc)
GOOD = {
    "reply": "hey you [laughs]",
    "mood_delta": {"energy": 0.1, "mischief": -0.05},
    "new_memory": "  The user likes   espresso. ",
}


def _config(max_reply_chars: int = 300) -> AppConfig:
    return AppConfig(
        model=ModelSection(default="gemini-3.5-flash-lite", fallback="gemini-3.1-flash-lite", thinking_level="LOW"),
        memory=MemorySection(enabled=True, retrieval_top_k=5),
        companion=CompanionSection(max_reply_chars=max_reply_chars, max_output_tokens=400),
    )


def _embed(text: str) -> list[float]:
    lower = text.lower()
    if "espresso" in lower or "coffee" in lower:
        return [1.0, 0.0, 0.0, 0.0]
    if "python" in lower:
        return [0.0, 1.0, 0.0, 0.0]
    return [0.0, 0.0, 0.0, 1.0]


class _FakeModel:
    def __init__(self, raw: dict[str, Any] | None = None) -> None:
        self.raw = raw or dict(GOOD)
        self.calls: list[dict[str, Any]] = []

    async def generate_json(self, system_instruction, contents, schema, image=None, *, source="chat"):
        self.calls.append({"system": system_instruction, "contents": contents, "schema": schema, "source": source})
        return dict(self.raw)


def _brain(tmp_path: Path, model: Any, memory: MemoryStore | None = None) -> CompanionBrain:
    return CompanionBrain(
        _config(),
        model,
        ChatHistory(tmp_path / "history", clock=lambda: NOW),
        memory,
        mood_path=tmp_path / "memory" / "mood.json",
        clock=lambda: NOW,
    )


# --------------------------------------------------------------- schema


def test_schema_shape() -> None:
    s = build_schema()
    assert isinstance(s, types.Schema) and s.type == types.Type.OBJECT
    assert s.required == ["reply", "mood_delta", "new_memory", "correction", "react"]
    assert s.property_ordering == s.required == list(s.properties)
    assert "tone" not in s.properties  # voice variety was removed; only roleplay characters have a voice of their own
    assert s.properties["new_memory"].nullable is True
    assert s.properties["new_memory"].type == types.Type.STRING
    assert s.properties["react"].nullable is True and s.properties["react"].type == types.Type.STRING
    delta = s.properties["mood_delta"]
    assert delta.type == types.Type.OBJECT and set(delta.properties) == {"energy", "mischief"}
    # SDK accepts it in a JSON-mode config.
    types.GenerateContentConfig(response_mime_type="application/json", response_schema=s)


# ----------------------------------------------------------- validation


def test_validate_good() -> None:
    r = parse_and_validate(GOOD)
    assert r.reply == "hey you [laughs]"
    assert r.mood_delta == {"energy": 0.1, "mischief": -0.05}
    assert r.new_memory == "The user likes espresso."


@pytest.mark.parametrize("reply", ["", "   ", None])
def test_validate_empty_reply_raises(reply: Any) -> None:
    with pytest.raises(BrainValidationError):
        parse_and_validate({**GOOD, "reply": reply})


def test_validate_non_dict_raises() -> None:
    with pytest.raises(BrainValidationError):
        parse_and_validate(["nope"])


def test_validate_truncates_long_reply() -> None:
    r = parse_and_validate({**GOOD, "reply": "word " * 100}, max_reply_chars=50)
    assert len(r.reply) <= 50 and r.reply.endswith("…")


def test_validate_clamps_delta_and_ignores_unknown_fields() -> None:
    r = parse_and_validate(
        {**GOOD, "emotion": "furious", "mood_delta": {"energy": 5, "mischief": "x"}}
    )
    assert "emotion" not in r.to_dict()
    assert r.mood_delta == {"energy": 0.2, "mischief": 0.0}
    r = parse_and_validate({**GOOD, "mood_delta": {"energy": -0.9}})
    assert r.mood_delta == {"energy": -0.2, "mischief": 0.0}


@pytest.mark.parametrize("mem", [None, "", "   ", "null", 42])
def test_validate_new_memory_empty_becomes_none(mem: Any) -> None:
    assert parse_and_validate({**GOOD, "new_memory": mem}).new_memory is None


@pytest.mark.parametrize(
    ("raw", "react"),
    [(None, None), ("\U0001f44d", "\U0001f44d"), (" \u2764\ufe0f ", "\u2764\ufe0f"), ("too long string here", None),
     ("\U0001f44d" * 9, None), ("lol", None), (":fire:", None), ("null", None), ("", None), (7, None)],
)
def test_validate_react(raw: Any, react: str | None) -> None:
    assert parse_and_validate({**GOOD, "react": raw}).react == react
    assert parse_and_validate(GOOD).react is None  # the field may be missing


# -------------------------------------------------------------- prompting


def test_build_contents_order_and_window() -> None:
    history = [{"role": "user" if i % 2 == 0 else "assistant", "content": f"m{i}"} for i in range(HISTORY_TURNS + 8)]
    contents = build_contents(history, ["likes espresso", "uses python"], "now")
    assert contents[0] == {"role": "user", "parts": [{"text": MEMORY_HEADER + "\n- likes espresso\n- uses python"}]}
    middle = contents[1:-1]
    assert [c["parts"][0]["text"] for c in middle] == [f"m{i}" for i in range(8, HISTORY_TURNS + 8)]
    assert middle[-1]["role"] == "model"
    assert contents[-1] == {"role": "user", "parts": [{"text": "now"}]}


def test_build_contents_without_facts_has_no_memory_turn() -> None:
    contents = build_contents([], [], "hi")
    assert contents == [{"role": "user", "parts": [{"text": "hi"}]}]


def test_build_contents_image_part_on_last_user_turn() -> None:
    contents = build_contents([{"role": "assistant", "content": "yo"}], [], "look", (b"\x89PNG", "image/png"))
    assert contents[-1]["parts"] == [
        {"text": "look"},
        {"inline_data": {"mime_type": "image/png", "data": b"\x89PNG"}},
    ]
    # SDK accepts the dict shape.
    types.Content.model_validate(contents[-1])


def _reply_to(content: str = "tabs are better", *, name: str = "Neuro", bot: bool = True) -> dict[str, Any]:
    return {"message_id": "5", "author_name": name, "is_from_bot": bot, "content": content}


def _last_text(reply_to: dict[str, Any] | None) -> str:
    return build_contents([], [], "about that...", reply_to=reply_to)[-1]["parts"][0]["text"]


def test_build_contents_reply_prefix_says_whose_message_it_was() -> None:
    assert _last_text(_reply_to()) == (
        '[The user is replying to your earlier message: "tabs are better"]\n\nabout that...'
    )
    assert _last_text(_reply_to(name="ricky", bot=False)) == (
        '[The user is replying to ricky\'s earlier message: "tabs are better"]\n\nabout that...'
    )
    assert _last_text(None) == "about that..."


def test_build_contents_reply_quote_is_capped_and_has_no_cues() -> None:
    text = _last_text(_reply_to("[sigh] " + "x" * 400))
    assert '"' + "x" * 300 + '"' in text and "[sigh]" not in text
    assert '"(no text)"' in _last_text(_reply_to(""))  # e.g. a reply to a picture


async def test_reply_context_reaches_the_model_but_not_the_history(tmp_path: Path) -> None:
    model = _FakeModel()
    brain = _brain(tmp_path, model)
    await brain.companion_turn("about that...", reply_to=_reply_to())
    sent = model.calls[0]["contents"][-1]["parts"][0]["text"]
    assert sent.startswith("[The user is replying to your earlier message:") and sent.endswith("about that...")
    assert brain.history.load_messages(brain.companion_chat_id())[0]["content"] == "about that..."


def test_build_contents_strips_cues_from_past_text_only() -> None:
    history = [
        {"role": "assistant", "content": "[laugh] hello"},
        {"role": "assistant", "content": "you said [whispers] later [sigh]"},
        {"role": "assistant", "content": "[gasp]"},  # cue only: skipped, never an empty part
    ]
    contents = build_contents(history, ["[sigh] an old turn"], "say [laugh] please")
    assert [c["parts"][0]["text"] for c in contents] == [
        MEMORY_HEADER + "\n- an old turn",
        "hello",
        "you said later",
        "say [laugh] please",
    ]


async def test_history_cues_hidden_from_model_but_fresh_reply_keeps_them(tmp_path: Path) -> None:
    model = _FakeModel({**GOOD, "reply": "[sigh] fine.", "new_memory": None})
    brain = _brain(tmp_path, model)
    chat_id = brain.companion_chat_id()
    brain.history.append(chat_id, "assistant", "[laugh] hello")

    result = await brain.companion_turn("hi", input_source="discord-voice")

    assert [c["parts"][0]["text"] for c in model.calls[0]["contents"]] == ["hello", "hi"]
    assert result.reply == "[sigh] fine."
    # Storage keeps every cue as written.
    assert [m["content"] for m in brain.history.load_messages(chat_id)] == ["[laugh] hello", "hi", "[sigh] fine."]


def test_system_instruction_includes_mood_time_summary() -> None:
    text = build_system_instruction(MoodState(energy=0.9, mischief=0.1), NOW, "User is Ric.", max_reply_chars=123)
    assert "123 characters" in text and "energy high" in text
    assert "Current time:" in text and "[Memory Summary]\nUser is Ric." in text


# --------------------------------------------------------- time awareness

LONDON = timezone(timedelta(0), "Europe/London")
FROZEN = datetime(2026, 12, 22, 21, 47, tzinfo=LONDON)


def test_system_instruction_time_line() -> None:
    text = build_system_instruction(MoodState(), FROZEN)
    line = "Current time: Tuesday, 22 December 2026, 21:47 (Europe/London). Time of day: late evening."
    assert line in text.splitlines()
    assert "[Your mood]" in text and "[Local time]" not in text


@pytest.mark.parametrize(
    ("hour", "minute", "label"),
    [(4, 59, "night"), (5, 0, "morning"), (11, 59, "morning"), (12, 0, "afternoon"), (16, 59, "afternoon"),
     (17, 0, "evening"), (20, 59, "evening"), (21, 0, "late evening"), (23, 59, "late evening"), (0, 0, "night")],
)
def test_time_of_day_boundaries(hour: int, minute: int, label: str) -> None:
    text = build_system_instruction(MoodState(), FROZEN.replace(hour=hour, minute=minute))
    assert f"{hour:02}:{minute:02} (Europe/London). Time of day: {label}." in text


@pytest.mark.parametrize(
    ("gap", "words"),
    [(timedelta(seconds=-5), "just now"), (timedelta(seconds=30), "just now"), (timedelta(seconds=60), "1 minute ago"),
     (timedelta(minutes=5), "5 minutes ago"), (timedelta(minutes=59, seconds=59), "59 minutes ago"),
     (timedelta(hours=1), "1 hour ago"), (timedelta(hours=2), "2 hours ago"), (timedelta(hours=23, minutes=59), "23 hours ago"),
     (timedelta(days=1), "1 day ago"), (timedelta(days=3), "3 days ago")],
)
def test_gap_since_last_reply(gap: timedelta, words: str) -> None:
    text = build_system_instruction(MoodState(), FROZEN, last_reply_at=(FROZEN - gap).astimezone(timezone.utc))
    assert f"\nYour last message to this user was {words}." in text


def test_last_reply_at_uses_the_last_assistant_entry() -> None:
    entries = [
        {"ts": "2026-12-22T10:00:00+00:00", "role": "assistant", "content": "a"},
        {"ts": "2026-12-22T11:00:00+00:00", "role": "assistant", "content": "b"},
        {"ts": "2026-12-22T12:00:00+00:00", "role": "user", "content": "c"},
    ]
    assert last_reply_at(entries) == datetime(2026, 12, 22, 11, tzinfo=timezone.utc)
    assert last_reply_at(entries[2:]) is None and last_reply_at([]) is None
    assert last_reply_at([{"ts": "", "role": "assistant", "content": "a"}]) is None


async def test_time_and_gap_are_rebuilt_every_turn_and_never_stored(tmp_path: Path) -> None:
    now = FROZEN
    model = _FakeModel()
    brain = CompanionBrain(
        _config(), model, ChatHistory(tmp_path / "history", clock=lambda: now),
        mood_path=tmp_path / "mood.json", clock=lambda: now,
    )
    await brain.companion_turn("hi")
    now += timedelta(hours=4)
    await brain.companion_turn("hey")

    first, second = (call["system"] for call in model.calls)
    assert "22 December 2026, 21:47" in first and "Your last message to this user was" not in first
    assert "Wednesday, 23 December 2026, 01:47 (Europe/London). Time of day: night." in second
    assert "Your last message to this user was 4 hours ago." in second
    # The prompt shows the pause, but neither its messages nor the stored ones carry a time.
    assert [c["parts"][0]["text"] for c in model.calls[1]["contents"]] == [
        "[Tuesday 22 December, 21:47]", "hi", GOOD["reply"], "[4 hours later, Wednesday 23 December, 01:47]", "hey"]
    path = tmp_path / "history" / f"{brain.companion_chat_id()}.jsonl"
    stored = [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines()[1:]]
    assert [m["content"] for m in stored] == ["hi", GOOD["reply"], "hey", GOOD["reply"]]
    assert all(set(m) == {"ts", "role", "content"} for m in stored)


def test_default_clock_is_local_time_with_a_timezone_name(tmp_path: Path) -> None:
    brain = CompanionBrain(_config(), _FakeModel(), ChatHistory(tmp_path / "history"), mood_path=tmp_path / "memory" / "mood.json")
    now = brain._clock()
    assert now.utcoffset() == datetime.now().astimezone().utcoffset() and now.tzname()


def test_persona_time_rule() -> None:
    assert "do not mention the time, the late" in COMPANION_SYSTEM_PROMPT


# ------------------------------------------------------------------ brain


async def test_companion_turn_end_to_end(tmp_path: Path) -> None:
    memory = MemoryStore(_config(), embedder=_embed, embedding_dim=4, base_dir=tmp_path)
    memory.add_fact("The user drinks coffee daily.")
    model = _FakeModel()
    brain = _brain(tmp_path, model, memory)

    result = await brain.companion_turn("want an espresso?")

    call = model.calls[0]
    assert call["source"] == "chat"
    assert call["contents"][0]["parts"][0]["text"].startswith(MEMORY_HEADER + "\n- The user drinks coffee daily. (saved 20")
    assert call["contents"][-1]["parts"][0]["text"] == "want an espresso?"
    chat_id = brain.companion_chat_id()
    assert brain.history.get_chat(chat_id).title == "Companion"
    assert brain.history.load_messages(chat_id) == [
        {"role": "user", "content": "want an espresso?"},
        {"role": "assistant", "content": "hey you [laughs]"},
    ]
    assert memory.has_fact("The user likes espresso.")
    mood = MoodState.load(tmp_path / "memory" / "mood.json")
    assert mood.energy == pytest.approx(0.6) and mood.mischief == pytest.approx(0.45)
    assert result.mood["energy"] == pytest.approx(0.6)
    memory.close()


async def test_retrieved_facts_come_before_turns(tmp_path: Path) -> None:
    memory = MemoryStore(_config(), embedder=_embed, embedding_dim=4, base_dir=tmp_path)
    memory.add_turn("user", "I love coffee in the morning")
    memory.add_fact("The user prefers espresso.")
    (tmp_path / "memory" / "recent.jsonl").unlink()  # nothing excluded as "recent"
    model = _FakeModel({**GOOD, "new_memory": None})
    await _brain(tmp_path, model, memory).companion_turn("coffee?")
    block = model.calls[0]["contents"][0]["parts"][0]["text"]
    assert block.index("The user prefers espresso.") < block.index("I love coffee")
    memory.close()


async def test_a_follow_up_finds_what_was_talked_about(tmp_path: Path) -> None:
    memory = MemoryStore(_config(), embedder=_embed, embedding_dim=4, base_dir=tmp_path)
    memory.add_fact("The user drinks coffee daily.")
    model, now = _FakeModel({**GOOD, "reply": "Oh?", "new_memory": None}), datetime(2026, 12, 24, 20, 0, tzinfo=timezone.utc)
    brain = _brain(tmp_path, model, memory)
    brain._clock = lambda: now
    brain.history._clock = lambda: now

    async def block(text: str) -> str:
        await brain.companion_turn(text)
        return model.calls[-1]["contents"][0]["parts"][0]["text"]

    await brain.companion_turn("the coffee machine is broken")
    assert "drinks coffee" in await block("should i get a new one")
    await brain.companion_turn("coffee!")
    now += timedelta(hours=2)
    assert "drinks coffee" not in await block("should i get a new one")  # that was another conversation
    memory.close()


async def test_a_date_that_was_copied_from_the_prompt_is_not_stored(tmp_path: Path) -> None:
    memory = MemoryStore(_config(), embedder=_embed, embedding_dim=4, base_dir=tmp_path)
    memory.add_fact("The user likes tea.")
    model = _FakeModel({**GOOD, "new_memory": "The user likes tea. (saved 2026-12-24)"})
    await _brain(tmp_path, model, memory).companion_turn("tea is nice")
    assert memory.vector_count() == 1
    memory.close()


async def test_new_memory_exact_dedupe(tmp_path: Path) -> None:
    memory = MemoryStore(_config(), embedder=_embed, embedding_dim=4, base_dir=tmp_path)
    brain = _brain(tmp_path, _FakeModel(), memory)
    await brain.companion_turn("one")
    await brain.companion_turn("two")
    rows = memory._conn.execute("SELECT COUNT(*) FROM memory_entries WHERE kind='fact'").fetchone()
    assert rows[0] == 1
    memory.close()


async def test_proactive_turn_saves_only_assistant(tmp_path: Path) -> None:
    model = _FakeModel({**GOOD, "new_memory": None})
    brain = _brain(tmp_path, model)
    result = await brain.proactive_turn("Ask how the user is feeling.")
    assert result.source == "proactive" and model.calls[0]["source"] == "proactive"
    assert "Ask how the user is feeling." in model.calls[0]["contents"][-1]["parts"][0]["text"]
    assert brain.history.load_messages(brain.companion_chat_id()) == [
        {"role": "assistant", "content": "hey you [laughs]"}
    ]


def _at(ts: datetime, role: str, content: str, **more: Any) -> dict[str, Any]:
    return {"ts": ts.astimezone(timezone(timedelta(hours=9))).isoformat(), "role": role, "content": content, **more}


def _texts(contents: list[dict[str, Any]]) -> list[tuple[str, str]]:
    return [(c["role"], c["parts"][0]["text"]) for c in contents]


def test_the_prompt_shows_where_the_chat_paused() -> None:
    """Without it 30 messages from three days look like one conversation, and "tonight" in all of them is today."""
    history = [
        _at(NOW - timedelta(days=2, minutes=1), "user", "packing tonight"), _at(NOW - timedelta(days=2), "assistant", "Good luck."),
        _at(NOW - timedelta(hours=9), "assistant", "Are you up?"), _at(NOW - timedelta(minutes=59), "user", "yes"),
        {"role": "assistant", "content": "no time stored"}, {"ts": "nonsense", "role": "user", "content": "hm"},
    ]
    assert _texts(build_contents(history, ["a fact"], "hey", now=NOW)) == [
        ("user", MEMORY_HEADER + "\n- a fact"),
        ("user", "[Friday 18 December, 21:14]"), ("user", "packing tonight"), ("model", "Good luck."),
        ("user", "[1 day later, Sunday 20 December, 12:15]"), ("model", "Are you up?"),  # never inside a message of hers
        ("user", "[8 hours later, Sunday 20 December, 20:16]"), ("user", "yes"), ("model", "no time stored"), ("user", "hm"), ("user", "hey"),
    ]
    assert _texts(build_contents(history[3:4], [], "hey", now=NOW)) == [("user", "yes"), ("user", "hey")]  # all of it just now
    assert _texts(build_contents(history[3:4], [], "hey", now=NOW + timedelta(minutes=30)))[-2:] == [
        ("user", "[1 hour later, Sunday 20 December, 21:45]"), ("user", "hey")]


async def test_a_roleplay_has_no_notes_about_real_time(tmp_path: Path) -> None:
    now = NOW - timedelta(days=1)
    model = _FakeModel({**GOOD, "reply": "[3 hours later, Friday 25 December, 08:30] The ship lands."})
    brain = CompanionBrain(
        _config(), model, ChatHistory(tmp_path / "history", clock=lambda: now), mood_path=tmp_path / "mood.json", clock=lambda: now)
    scene = brain.history.create_roleplay_chat("Space", "On a ship.")
    first = await brain.companion_turn("we fly", chat_id=scene)
    now = NOW
    await brain.companion_turn("and now?", chat_id=scene)
    assert first.reply == model.raw["reply"]  # there it can be part of the story
    assert _texts(model.calls[1]["contents"]) == [("user", "we fly"), ("model", first.reply), ("user", "and now?")]


@pytest.mark.parametrize(("reply", "said"), [
    ("[9 hours later, Friday 25 December, 08:30] Morning.", "Morning."), ("[Friday 25 December, 08:30]\n[image] Nice cat.", "Nice cat."),
    ("[sigh] Fine.", "[sigh] Fine."), ("It says [image] there.", "It says [image] there."), ("[3 people later] ok", "[3 people later] ok"),
])
async def test_a_note_that_the_model_copies_is_cut_off(tmp_path: Path, reply: str, said: str) -> None:
    result = await _brain(tmp_path, _FakeModel({**GOOD, "reply": reply})).companion_turn("hi", input_source="discord-voice")
    assert result.reply == said


async def test_the_prompt_says_which_message_came_with_a_picture(tmp_path: Path) -> None:
    model = _FakeModel()
    brain = _brain(tmp_path, model)
    for text, image in (("look at him", (b"jpg", "image/jpeg")), ("", (b"jpg", "image/jpeg")), ("cute, right?", None)):
        await brain.companion_turn(text, image=image)
    sent = [text for role, text in _texts(model.calls[-1]["contents"]) if role == "user"]
    assert sent == ["[image] look at him", "[image]", "cute, right?"]
    entries = brain.history.load_entries(brain.companion_chat_id())
    assert [bool(e.get("image")) for e in entries if e["role"] == "user"] == [True, True, False]


async def test_what_was_said_in_a_failed_turn_is_not_lost(tmp_path: Path) -> None:
    """The user sees it in the channel and does not say it again, so she must know it."""
    model = _FakeModel()
    brain = _brain(tmp_path, model)
    chat = brain.companion_chat_id()

    async def fails(text: str, **more: Any) -> None:
        model.raw = {**GOOD, "reply": ""}
        with pytest.raises(BrainValidationError):
            await brain.companion_turn(text, chat, **more)
        model.raw = dict(GOOD)

    await fails("my exam is on friday", image=(b"jpg", "image/jpeg"))
    await fails("hello?")
    await fails("(a timer)", input_source="watch")  # nobody said that
    assert brain.history.load_messages(chat) == []
    await brain.companion_turn("so?", chat)
    assert _texts(model.calls[-1]["contents"]) == [("user", "[image] my exam is on friday"), ("user", "hello?"), ("user", "so?")]
    assert [m["content"] for m in brain.history.load_messages(chat)] == ["my exam is on friday", "hello?", "so?", GOOD["reply"]]
    await brain.companion_turn("ok", chat)
    assert len(brain.history.load_messages(chat)) == 6  # written once

    await fails("same again")
    await brain.companion_turn("same again", chat)  # "try again" in the app, or typed again
    assert [text for _, text in _texts(model.calls[-1]["contents"])].count("same again") == 1
    assert [m["content"] for m in brain.history.load_messages(chat)].count("same again") == 1

    await fails("said twice")
    await brain.companion_turn("said twice\nand more", chat)  # typed again, and the next message became one turn with it
    assert "said twice" not in [text for _, text in _texts(model.calls[-1]["contents"])]
    assert [m["content"] for m in brain.history.load_messages(chat)][-2:] == ["said twice\nand more", GOOD["reply"]]


async def test_a_failed_message_of_a_guest_is_not_noted_as_the_owners(tmp_path: Path) -> None:
    model = _FakeModel()
    memory = MemoryStore(_config(), embedder=_embed, embedding_dim=4, base_dir=tmp_path)
    brain = _brain(tmp_path, model, memory)
    chat = brain.companion_chat_id()
    model.raw = {**GOOD, "reply": ""}
    with pytest.raises(BrainValidationError):
        await brain.companion_turn("I have a secret", chat, speaker={"id": "42", "name": "Alice", "is_owner": False})
    model.raw = dict(GOOD)
    await brain.companion_turn("hi", chat)
    assert "I have a secret" in [m["content"] for m in brain.history.load_messages(chat)]  # everybody saw it in the channel
    assert [turn["user"] for turn in memory.learned.waiting_turns("owner")] == ["hi"]
    assert [exchange["user"] for exchange in memory.learned.waiting_exchanges()] == ["hi"]
    memory.close()


async def test_trouble_with_memory_or_files_does_not_cost_the_reply(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    class Broken:
        enabled = True
        learned = None

        def read_summary(self) -> str:
            return ""

        def retrieve(self, *_: Any, **__: Any) -> None:
            raise RuntimeError("database is locked")

        has_fact = add_fact = retrieve

    def in_use(*_: Any) -> None:
        raise PermissionError("in use by another program")

    brain = _brain(tmp_path, _FakeModel(), Broken())  # type: ignore[arg-type]
    brain.companion_chat_id()
    monkeypatch.setattr(MoodState, "save", in_use)
    monkeypatch.setattr(ChatHistory, "append", in_use)
    assert (await brain.companion_turn("hi")).reply == GOOD["reply"]
    warned = capsys.readouterr().err
    assert all(words in warned for words in ("search the memory", "store a fact", "save the mood", "save to chat history"))


@pytest.mark.parametrize(("text", "limit", "cut"), [
    ("One is short. Two is longer. Three never ends", 30, "One is short. Two is longer."), ("He said \"no.\" Then he left at once", 20, 'He said "no."'),
    ("One is short. Two is longer.", 28, "One is short. Two is longer."), ("Ok. It costs 3.50 euros in the shop", 20, "Ok. It costs 3.50…"),
])
def test_a_long_reply_ends_with_a_whole_sentence(text: str, limit: int, cut: str) -> None:
    result = parse_and_validate({"reply": text}, limit).reply
    assert result == cut and len(result) <= limit


async def test_failed_validation_writes_nothing(tmp_path: Path) -> None:
    brain = _brain(tmp_path, _FakeModel({**GOOD, "reply": ""}))
    with pytest.raises(BrainValidationError):
        await brain.companion_turn("hi")
    assert brain.history.load_messages(brain.companion_chat_id()) == []
    assert not (tmp_path / "memory" / "mood.json").exists()


async def test_image_passed_through_brain(tmp_path: Path) -> None:
    model = _FakeModel()
    await _brain(tmp_path, model).companion_turn("what's this", image=(b"jpg", "image/jpeg"))
    assert model.calls[0]["contents"][-1]["parts"][-1] == {"inline_data": {"mime_type": "image/jpeg", "data": b"jpg"}}


# ------------------------------------------------------------ vocal cue limits


async def _reply_after(tmp_path: Path, past: list[str], reply: str) -> tuple[str, list[str]]:
    """Run one turn on a chat holding ``past`` replies: (returned reply, stored assistant lines)."""
    brain = _brain(tmp_path, _FakeModel({**GOOD, "reply": reply, "new_memory": None}))
    chat_id = brain.companion_chat_id()
    for text in past:
        brain.history.append(chat_id, "user", "[laugh] user text never counts")
        brain.history.append(chat_id, "assistant", text)
    result = await brain.companion_turn("hi", input_source="discord-voice")
    lines = (tmp_path / "history" / f"{chat_id}.jsonl").read_text(encoding="utf-8").splitlines()
    stored = [item["content"] for item in map(json.loads, lines) if item.get("role") == "assistant"]
    return result.reply, stored


@pytest.mark.parametrize(
    ("past", "expected"),
    [
        ([], "[laugh] nice"),  # first reply ever
        (["a", "b", "[laugh] c"], "nice"),
        (["a", "[laugh] b", "c"], "nice"),
        (["[laugh] a", "b", "c"], "nice"),
        (["a", "b", "c"], "[laugh] nice"),
        (["[laugh] a", "b", "c", "d"], "[laugh] nice"),  # outside the window
    ],
)
async def test_laugh_frequency_enforced_and_saved(tmp_path: Path, past: list[str], expected: str) -> None:
    reply, stored = await _reply_after(tmp_path, past, "[laugh] nice")
    assert reply == expected
    assert stored == [*past, expected]  # history holds what the user actually heard


@pytest.mark.parametrize(
    ("reply", "after_laugh", "after_clean"),
    [
        ("funny [laugh] mate", "funny mate", "funny [laugh] mate"),
        ("[sigh] oh [laugh] no", "[sigh] oh no", "[sigh] oh no"),
        ("[laugh] oh [sigh] no", "oh [sigh] no", "[laugh] oh no"),
        ("[whispers] hey [laugh] you", "[whispers] hey you", "[whispers] hey you"),
        ("[sigh] hey [whispers] you", "[sigh] hey you", "[sigh] hey you"),
        ("[laugh] a [laugh] b", "a b", "[laugh] a b"),
        ("[gasp] wow", "[gasp] wow", "[gasp] wow"),
        ("[laugh]", "...", "[laugh]"),
    ],
)
def test_enforce_cues(reply: str, after_laugh: str, after_clean: str) -> None:
    assert enforce_cues(reply, [{"role": "assistant", "content": "[laugh] ha"}]) == after_laugh
    assert enforce_cues(reply, [{"role": "assistant", "content": "[sigh] meh"}]) == after_clean


async def test_laugh_limit_applies_to_proactive_turns(tmp_path: Path) -> None:
    brain = _brain(tmp_path, _FakeModel({**GOOD, "reply": "[laugh] still there?", "new_memory": None}))
    replies = [(await brain.proactive_turn("seed")).reply for _ in range(5)]
    laugh, plain = "[laugh] still there?", "still there?"
    assert replies == [laugh, plain, plain, plain, laugh]


async def test_old_laughs_are_not_rewritten(tmp_path: Path) -> None:
    past = [f"[laugh] old {i}" for i in range(71)]
    reply, stored = await _reply_after(tmp_path, past, "[laugh] new")
    assert reply == "new" and stored == [*past, "new"]


async def test_missing_history_file_allows_reply(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    brain = _brain(tmp_path, _FakeModel({**GOOD, "reply": "[laugh] hi", "new_memory": None}))
    monkeypatch.setattr(brain.history, "exists", lambda chat_id: True)  # deleted right after the check
    assert (await brain.companion_turn("yo", chat_id="2026-01-01-0000", input_source="discord-voice")).reply == "[laugh] hi"
    assert "could not read chat history (FileNotFoundError)" in capsys.readouterr().err


async def test_corrupt_history_file_allows_reply(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    brain = _brain(tmp_path, _FakeModel({**GOOD, "reply": "[laugh] hi", "new_memory": None}))
    chat_id = brain.companion_chat_id()
    path = tmp_path / "history" / f"{chat_id}.jsonl"
    path.write_bytes(b"\xff\xfe not utf-8\n")
    assert (await brain.companion_turn("yo", chat_id=chat_id, input_source="discord-voice")).reply == "[laugh] hi"
    assert "skipped 1 damaged line" in capsys.readouterr().err
    assert b"[laugh] hi" in path.read_bytes()  # still appended, nothing overwritten


# --------------------------------------------------- generate_json (mocked SDK)


class _Net(ConnectionError):
    pass


class _RL(Exception):
    code = 429


def _provider(tmp_path: Path, side_effect: Any) -> tuple[GeminiProvider, MagicMock, Path]:
    client = MagicMock()
    client.models.generate_content.side_effect = side_effect
    log = tmp_path / "requests.jsonl"
    return GeminiProvider(_config(), client=client, log_path=log), client, log


def _resp(obj: dict) -> SimpleNamespace:
    return SimpleNamespace(parsed=None, text=json.dumps(obj))


async def test_generate_json_call_shape_and_telemetry_source(tmp_path: Path) -> None:
    provider, client, log = _provider(tmp_path, [_resp(GOOD)])
    schema = build_schema()
    contents = [{"role": "user", "parts": [{"text": "hi"}]}]
    out = await provider.generate_json("SYS", contents, schema, (b"img", "image/png"), source="proactive")
    assert out == GOOD
    kwargs = client.models.generate_content.call_args.kwargs
    cfg = kwargs["config"]
    assert kwargs["model"] == "gemini-3.5-flash-lite"
    assert cfg.system_instruction == "SYS" and cfg.response_mime_type == "application/json"
    assert cfg.response_schema is schema and cfg.max_output_tokens == 400
    assert cfg.thinking_config.thinking_level == types.ThinkingLevel.LOW
    assert kwargs["contents"][-1]["parts"][-1] == {"inline_data": {"mime_type": "image/png", "data": b"img"}}
    assert contents == [{"role": "user", "parts": [{"text": "hi"}]}]  # caller's list untouched
    entry = json.loads(log.read_text().splitlines()[-1])
    assert entry["ok"] is True and entry["source"] == "proactive"
    client.models.generate_content_stream.assert_not_called()


async def test_generate_json_429_asks_each_model_once(tmp_path: Path) -> None:
    provider, client, log = _provider(tmp_path, _RL("429 RESOURCE_EXHAUSTED"))
    with pytest.raises(GeminiRateLimitError):
        await provider.generate_json("S", [{"role": "user", "parts": [{"text": "x"}]}], None, source="chat")
    assert client.models.generate_content.call_count == 2
    entry = json.loads(log.read_text().splitlines()[-1])
    assert entry["ok"] is False and entry["error"] == "rate_limited_429" and entry["source"] == "chat"


async def test_generate_json_network_retry_once_on_fallback(tmp_path: Path) -> None:
    provider, client, log = _provider(tmp_path, [_Net("reset"), _resp(GOOD)])
    await provider.generate_json("S", [{"role": "user", "parts": [{"text": "x"}]}], None)
    models = [c.kwargs["model"] for c in client.models.generate_content.call_args_list]
    assert models == ["gemini-3.5-flash-lite", "gemini-3.1-flash-lite"]
    assert json.loads(log.read_text().splitlines()[-1])["model"] == "gemini-3.1-flash-lite"


# ------------------------------------------------ persona / image path


def test_persona_prompt_in_system_instruction() -> None:
    text = build_system_instruction(MoodState(), NOW)
    assert text.startswith("You are Neuro, a sharp-tongued, playful AI companion")
    assert "[sigh], [gasp], [whispers], [laugh]" in text
    assert "react briefly to something visibly on screen" in text
    assert not re.search(r"\borb\b|emotion|sfx", text)


def test_persona_keeps_vocal_cues_off_by_default() -> None:
    """Guard: softer wording ("sparingly") had the model laughing in almost every reply."""
    assert "DEFAULT OFF" in COMPANION_SYSTEM_PROMPT
    assert "no reply has two" in COMPANION_SYSTEM_PROMPT  # both limits are also in enforce_cues


def test_persona_emoji_and_react_rules() -> None:
    assert "no emoji" not in COMPANION_SYSTEM_PROMPT
    assert "most replies have none, no reply more than 2" in COMPANION_SYSTEM_PROMPT
    assert "Never :shortcode: syntax" in COMPANION_SYSTEM_PROMPT
    assert "- react: one emoji" in COMPANION_SYSTEM_PROMPT


def test_worn_phrases_are_a_habit_and_not_plain_english() -> None:
    def said(*replies: str) -> list[dict[str, str]]:
        return [m for r in replies for m in ({"role": "user", "content": "hi"}, {"role": "assistant", "content": r})]

    history = said("Oh, look at that thing.", "One two three.", "[sigh] Famous last words, Sam.", "Four five six.", "Well, famous last words ✨",
                   "Seven!")
    history += [{"role": "user", "content": "/status"}, {"role": "assistant", "content": "Requests today: 5"}]
    assert last_openers(history) == ["four five six", "well famous last", "seven"]
    assert worn_phrases(history) == []  # twice is no habit
    history += said("Famous last words again.", "Do you want to know.", "Yes, you want to.", "If you want to.")
    assert worn_phrases(history) == ["famous last words"]  # "you want to" are words that everybody needs
    assert worn_phrases([]) == last_openers([]) == []


async def test_worn_phrases_are_in_the_prompt_but_not_in_a_roleplay(tmp_path: Path) -> None:
    model = _FakeModel()
    brain = _brain(tmp_path, model)
    scene = brain.history.create_roleplay_chat("Space", "On a ship.")
    for chat in (None, None, scene, scene):
        await brain.companion_turn("hi", chat_id=chat)
    assert ["[Worn out]" in call["system"] for call in model.calls] == [False, True, False, False]


async def test_a_proactive_turn_knows_what_she_brought_up_before(tmp_path: Path) -> None:
    model = _FakeModel()
    brain = _brain(tmp_path, model)
    chat = brain.companion_chat_id()
    for role, text in (("user", "hi"), ("assistant", "hello"), ("assistant", "How is the cake?"), ("user", "ok"), ("assistant", "good")):
        brain.history.append(chat, role, text)
    await brain.proactive_turn("Say something.")
    await brain.companion_turn("hey")
    first, second = (call["contents"][-1]["parts"][0]["text"] for call in model.calls)
    assert first.endswith("Choose another subject:\n- How is the cake?") and second == "hey"


async def test_a_reaction_costs_no_request_and_is_in_the_next_prompt(tmp_path: Path) -> None:
    model = _FakeModel()
    brain = _brain(tmp_path, model)
    await brain.companion_turn("one", chat_id="Friends", input_source="discord")
    await brain.note_reaction('[ricky reacted \U0001f44d to your message: "[sigh] fine"]', "Friends")
    assert len(model.calls) == 1
    await brain.companion_turn("two", chat_id="Friends", input_source="discord")
    shown = [content["parts"][0]["text"] for content in model.calls[1]["contents"]]
    assert shown[-2:] == ['[ricky reacted \U0001f44d to your message: "fine"]', "two"]  # without our own cue
    assert len(brain.history.list_chats()) == 1


def _inline_parts(contents: list[dict[str, Any]]) -> list[tuple[int, dict[str, Any]]]:
    return [(i, p) for i, c in enumerate(contents) for p in c["parts"] if "inline_data" in p]


def test_build_contents_no_image_part_when_image_none() -> None:
    contents = build_contents([{"role": "user", "content": "a"}, {"role": "assistant", "content": "b"}], ["f"], "c", None)
    assert _inline_parts(contents) == []


async def test_screenshot_path_only_when_image_given(tmp_path: Path) -> None:
    """Brain -> GeminiProvider.generate_json -> mocked SDK client: inline_data only with an image."""
    client = MagicMock()
    client.models.generate_content.side_effect = lambda **kw: _resp(GOOD)
    provider = GeminiProvider(_config(), client=client, log_path=tmp_path / "requests.jsonl")
    brain = _brain(tmp_path, provider)
    brain._schema = build_schema()

    await brain.companion_turn("no screenshot here")
    sent = client.models.generate_content.call_args.kwargs["contents"]
    assert _inline_parts(sent) == []

    await brain.companion_turn("what's on my screen?", image=(b"\x89PNGshot", "image/png"))
    sent = client.models.generate_content.call_args.kwargs["contents"]
    parts = _inline_parts(sent)
    assert len(parts) == 1
    idx, part = parts[0]
    assert idx == len(sent) - 1 and sent[idx]["role"] == "user"
    assert sent[idx]["parts"][0] == {"text": "what's on my screen?"}
    assert part == {"inline_data": {"mime_type": "image/png", "data": b"\x89PNGshot"}}
    types.Content.model_validate(sent[idx])
    # Earlier turns from history never carry the image again.
    assert all("inline_data" not in p for c in sent[:-1] for p in c["parts"])


async def test_generate_json_without_image_sends_contents_unchanged(tmp_path: Path) -> None:
    provider, client, _ = _provider(tmp_path, [_resp(GOOD)])
    contents = [{"role": "user", "parts": [{"text": "x"}]}]
    await provider.generate_json("S", contents, None)
    assert client.models.generate_content.call_args.kwargs["contents"] == contents


# --------------------------------------------------- speakers and channels


def test_system_instruction_names_the_speaker_last() -> None:
    def text(**speaker: Any) -> str:
        return build_system_instruction(MoodState(), NOW, "A summary.", speaker=speaker or None)

    before = text()
    assert "You are talking to" not in before
    assert text(id="7", name="Ric", is_owner=True) == f"{before}\n\nYou are talking to Ric (owner) via Discord."
    assert text(id="8", name="Alice", is_owner=False) == f"{before}\n\nYou are talking to Alice (guest) via Discord."
    assert text(id=None, name="Ric", is_owner=True) == f"{before}\n\nYou are talking to Ric (owner)."


async def test_the_owner_is_the_default_speaker(tmp_path: Path) -> None:
    model = _FakeModel()
    brain = _brain(tmp_path, model)
    brain.config.discord.owner_name = "sam"
    await brain.companion_turn("hi")
    await brain.proactive_turn("say hi")
    await brain.companion_turn("hi", input_source="discord", speaker={"id": "8", "name": "Alice", "is_owner": False})
    assert [c["system"].rsplit("\n\n", 1)[1] for c in model.calls] == [
        "You are talking to sam (owner).", "You are talking to sam (owner).",
        "You are talking to Alice (guest) via Discord.",
    ]
    stored = brain.history.load_messages(brain.companion_chat_id())
    assert not any("Alice" in m["content"] for m in stored)


async def test_discord_chats_are_found_by_title_and_never_mixed(tmp_path: Path) -> None:
    brain = _brain(tmp_path, _FakeModel())
    await brain.companion_turn("private", chat_id="Companion", input_source="discord")
    await brain.companion_turn("one", chat_id="Friends", input_source="discord")
    await brain.note_reaction("two", "Friends")
    chats = {c.title: c.id for c in brain.history.list_chats()}
    assert set(chats) == {"Companion", "Friends"}

    def said(title: str) -> list[str]:
        return [m["content"] for m in brain.history.load_messages(chats[title]) if m["role"] == "user"]

    assert said("Companion") == ["private"] and said("Friends") == ["one", "two"]
    await brain.companion_turn("by id", chat_id=chats["Friends"], input_source="discord")
    await brain.companion_turn("gone", chat_id="2020-01-01-0000")  # a terminal chat that was deleted
    assert said("Friends")[-1] == "by id" and said("Companion")[-1] == "gone"


@pytest.mark.parametrize(("speaker", "key"), [
    (None, "owner"),
    ({"id": None, "name": "ricky", "is_owner": True}, "owner"),
    ({"id": "7", "name": "ricky", "is_owner": True}, "owner"),
    ({"id": "987", "name": "Alice", "is_owner": False}, "987"),
    ({"id": "", "name": "someone", "is_owner": False}, "owner"),
])
def test_speaker_key(speaker: dict[str, Any] | None, key: str) -> None:
    assert speaker_key(speaker) == key


async def test_each_speaker_has_their_own_memory(tmp_path: Path) -> None:
    alice = {"id": "987", "name": "Alice", "is_owner": False}
    memory = MemoryStore(_config(), embedder=_embed, embedding_dim=4, base_dir=tmp_path)
    memory.summary_path.write_text("The owner is building a robot.", encoding="utf-8")
    memory.add_fact("The user drinks coffee daily.")
    model = _FakeModel()  # every reply stores "The user likes espresso."
    brain = _brain(tmp_path, model, memory)

    async def prompt(speaker: Any) -> tuple[str, str]:
        await brain.companion_turn("coffee?", input_source="discord", speaker=speaker)
        call = model.calls[-1]
        return call["contents"][0]["parts"][0]["text"], call["system"]

    first, system = await prompt(alice)
    assert "drinks coffee" not in first and "building a robot" not in system
    assert memory.has_fact("The user likes espresso.", "987") and not memory.has_fact("The user likes espresso.")
    memory.add_fact("The user roasts coffee.", "987")

    first, system = await prompt(None)
    assert first.startswith(MEMORY_HEADER + "\n- The user drinks coffee daily. (saved ") and first.count("\n") == 1 and "building a robot" in system
    assert memory.has_fact("The user likes espresso.")  # the same words, stored again for the owner

    first, _ = await prompt(alice)
    assert "roasts coffee" in first and "drinks coffee" not in first
    memory.close()


async def test_turns_without_a_chat_go_to_the_configured_one(tmp_path: Path) -> None:
    brain = _brain(tmp_path, _FakeModel())
    renamed = brain.history.create_chat("chat")
    brain.config.discord.active_chat_id = "chat"
    await brain.proactive_turn("say hi")
    assert [c.id for c in brain.history.list_chats()] == [renamed]  # no second chat with the old name
    assert len(brain.history.load_messages(renamed)) == 1
    brain.config.discord.active_chat_id = renamed  # an id works too
    assert brain.companion_chat_id() == renamed
