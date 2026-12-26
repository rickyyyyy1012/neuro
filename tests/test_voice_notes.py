"""Voice notes in Discord, offline: attachments, the service and Whisper are fakes."""

from __future__ import annotations

import asyncio
from datetime import datetime, timezone
from itertools import count
import logging
from pathlib import Path
import sys
import threading
from types import SimpleNamespace
from typing import Any

import pytest

discord = pytest.importorskip("discord")
pytest.importorskip("audioop")

from core.config import AppConfig  # noqa: E402
from discord_bot import voice_receive  # noqa: E402
from discord_bot.client import NeuroBot  # noqa: E402
from discord_bot.config import DiscordConfig  # noqa: E402
from discord_bot.features import voice_notes  # noqa: E402
from discord_bot.features.voice_notes import NOT_HEARD, UNLOAD_AFTER_S, VoiceNotes, setup  # noqa: E402
from discord_bot.rp import ThreadRegistry  # noqa: E402
from discord_bot.voice_receive import Whisper  # noqa: E402

CHANNEL_ID, THREAD_ID, OWNER_ID, GUEST_ID = 42, 77, 7, 8
MB = 1024 * 1024


class FakeModel:
    """faster-whisper's model: every file "says" its own bytes. ``gate`` holds it up, ``broken`` makes it fail."""

    def __init__(self) -> None:
        self.gate = threading.Event()
        self.gate.set()
        self.started = threading.Event()
        self.broken = False
        self.calls: list[tuple[bytes, dict[str, Any]]] = []
        self.threads: list[threading.Thread] = []
        self.running = self.most_at_once = 0

    def transcribe(self, data: bytes, **options: Any) -> tuple[Any, None]:
        self.calls.append((data, options))
        self.threads.append(threading.current_thread())
        self.running += 1
        self.most_at_once = max(self.most_at_once, self.running)
        self.started.set()
        try:
            assert self.gate.wait(5)
            if self.broken:
                raise ValueError("not audio")
        finally:
            self.running -= 1
        return iter([SimpleNamespace(text=f" {word}") for word in data.decode().split()]), None


class FakeChannel:
    def __init__(self, channel_id: int = CHANNEL_ID) -> None:
        self.id, self.sent = channel_id, []
        self.typing_started = self.typing_now = 0
        self.refuses = False

    def typing(self) -> FakeChannel:
        return self

    async def __aenter__(self) -> None:
        if self.refuses:
            raise OSError
        self.typing_started += 1
        self.typing_now += 1

    async def __aexit__(self, *_exc: Any) -> None:
        self.typing_now -= 1

    async def send(self, text: str, **_kw: Any) -> Any:
        if self.refuses:
            raise OSError
        self.sent.append(text)
        return SimpleNamespace()


class FakeAttachment:
    def __init__(self, filename: str = "voice-message.ogg", data: bytes = b"hello there", *, size: int | None = None,
                 mime: str = "audio/ogg", error: Exception | None = None) -> None:
        self.filename, self.data, self.content_type, self.error = filename, data, mime, error
        self.size = len(data) if size is None else size

    async def read(self) -> bytes:
        if self.error is not None:
            raise self.error
        return self.data


class FakeService:
    def __init__(self) -> None:
        self.sent: list[dict[str, Any]] = []

    async def send_chat(self, text: str, **extra: Any) -> str:
        self.sent.append({"text": text, **extra})
        return extra["request_id"]

    async def close(self) -> None: ...


@pytest.fixture(autouse=True)
def no_decoding(monkeypatch: pytest.MonkeyPatch) -> None:
    """PyAV is only in the bot's own environment."""
    monkeypatch.setattr(voice_receive, "decode_audio", lambda data: data)


@pytest.fixture
def model(monkeypatch: pytest.MonkeyPatch) -> FakeModel:
    """What our own Whisper loads. ``made`` counts how often."""
    fake = FakeModel()
    fake.made = []  # type: ignore[attr-defined]

    def make(name: str, **options: Any) -> FakeModel:
        fake.made.append((name, options))  # type: ignore[attr-defined]
        return fake

    monkeypatch.setitem(sys.modules, "faster_whisper", SimpleNamespace(WhisperModel=make))
    return fake


def _bot(tmp_path: Path, *, app: AppConfig | None = None, **config: Any) -> Any:
    registry = ThreadRegistry(tmp_path / "threads.json")
    settings = {"chat_channel_id": CHANNEL_ID, "active_chat_id": "Friends", "owner_user_id": OWNER_ID, **config}
    bot: Any = NeuroBot(DiscordConfig(guild_id=1, **settings), FakeService(), registry)  # type: ignore[arg-type]
    bot.bridge.channel, bot.bridge.bot_user_id = FakeChannel(), 999
    app = app or AppConfig()
    setup(bot, lambda: app)
    return bot


def _notes(bot: Any) -> VoiceNotes:
    return bot._message_listeners[0].__self__


MESSAGE_IDS = count(1)


def _message(*attachments: FakeAttachment, text: str = "", channel: FakeChannel | None = None,
             author_id: int = OWNER_ID, is_bot: bool = False, system: bool = False) -> Any:
    return SimpleNamespace(
        author=SimpleNamespace(id=author_id, bot=is_bot, display_name="Ric"), webhook_id=None, reference=None,
        channel=channel or FakeChannel(), clean_content=text, attachments=list(attachments), is_system=lambda: system,
        id=next(MESSAGE_IDS), created_at=datetime.now(timezone.utc), stickers=[], poll=None, message_snapshots=[],
    )


async def _until(check: Any) -> None:
    async with asyncio.timeout(5):
        while not check():
            await asyncio.sleep(0.005)


async def test_a_voice_note_becomes_a_turn(
    tmp_path: Path, model: FakeModel, caplog: pytest.LogCaptureFixture
) -> None:
    caplog.set_level(logging.DEBUG)
    bot, message = _bot(tmp_path), _message(FakeAttachment(data=b"my secret plan"))
    await bot.on_message(message)
    (turn,) = bot.service.sent
    assert turn["text"] == "[voice note] my secret plan"
    assert turn["speaker"] == {"id": str(OWNER_ID), "name": "Ric", "is_owner": True}
    assert (turn["chat_id"], turn["channel_id"], turn["image"]) == ("Friends", CHANNEL_ID, None)
    assert message.channel.sent == []
    assert model.made == [("base.en", {"local_files_only": True, "device": "cpu", "compute_type": "int8"})]  # type: ignore[attr-defined]
    assert model.threads[0] is not threading.main_thread()
    assert model.calls[0][1]["vad_filter"] is True
    assert "voice-message.ogg" in caplog.text and "secret" not in caplog.text
    bot.bridge.stop_all_typing()


async def test_a_guest_in_a_roleplay_thread(tmp_path: Path, model: FakeModel) -> None:
    bot = _bot(tmp_path)
    bot.bridge.roleplays.add(THREAD_ID, chat_id="2026-01-01-0000", title="Pirates", scenario_preview="At sea")
    await bot.on_message(_message(FakeAttachment("Ahoy.MP3"), channel=FakeChannel(THREAD_ID), author_id=GUEST_ID))
    (turn,) = bot.service.sent
    assert (turn["chat_id"], turn["speaker"]["id"], turn["speaker"]["is_owner"]) == (
        "2026-01-01-0000", str(GUEST_ID), False)
    bot.bridge.stop_all_typing()


async def test_text_image_and_several_files(tmp_path: Path, model: FakeModel) -> None:
    bot = _bot(tmp_path)
    picture = FakeAttachment("cat.png", b"PNG", mime="image/png")
    await bot.on_message(_message(FakeAttachment("a.ogg", b"one"), picture, FakeAttachment("b.wav", b"two"), text="look"))
    (turn,) = bot.service.sent
    assert turn["text"] == "look\n[voice note] one two" and turn["image"] == (b"PNG", "image/png")
    bot.bridge.stop_all_typing()


@pytest.mark.parametrize("extension", ["ogg", "opus", "mp3", "wav", "m4a"])
def test_the_supported_files(tmp_path: Path, extension: str) -> None:
    notes = VoiceNotes(_bot(tmp_path), AppConfig)
    assert notes.is_voice_note(FakeAttachment(f"note.{extension}", size=10 * MB))
    assert not notes.is_voice_note(FakeAttachment(f"note.{extension}", size=10 * MB + 1))


@pytest.mark.parametrize("attachment", [
    FakeAttachment(size=10 * MB + 1), FakeAttachment(data=b""), FakeAttachment("notes.pdf"), FakeAttachment("ogg"),
])
async def test_other_files_stay_a_note_in_the_text(
    tmp_path: Path, model: FakeModel, attachment: FakeAttachment
) -> None:
    bot, message = _bot(tmp_path), _message(attachment)
    assert not await _notes(bot).on_message(message)
    await bot.on_message(message)
    assert [turn["text"] for turn in bot.service.sent] == [f"[attachment: {attachment.filename} (you cannot open it)]"]
    assert model.calls == [] and message.channel.sent == []
    bot.bridge.stop_all_typing()


@pytest.mark.parametrize("message", [
    _message(FakeAttachment(), channel=FakeChannel(5)),
    _message(FakeAttachment(), is_bot=True),
    _message(FakeAttachment(), author_id=999),
    _message(FakeAttachment(), system=True),
], ids=["unmapped", "a bot", "itself", "system"])
async def test_messages_that_are_not_for_neuro(tmp_path: Path, model: FakeModel, message: Any) -> None:
    bot = _bot(tmp_path)
    assert not await _notes(bot).on_message(message)
    await bot.on_message(message)
    assert bot.service.sent == [] and model.calls == [] and message.channel.sent == []


async def test_disabled(tmp_path: Path, model: FakeModel) -> None:
    app = AppConfig()
    app.voice_notes.enabled = False
    bot = _bot(tmp_path, app=app)
    await bot.on_message(_message(FakeAttachment()))
    assert [turn["text"] for turn in bot.service.sent] == ["[attachment: voice-message.ogg (you cannot open it)]"] and model.calls == []
    bot.bridge.stop_all_typing()


@pytest.mark.parametrize("why", ["download", "transcription", "silence"])
async def test_a_failure_is_said_once_and_the_rest_still_gets_its_turn(
    tmp_path: Path, model: FakeModel, why: str
) -> None:
    bot = _bot(tmp_path)
    model.broken = why == "transcription"
    error = OSError() if why == "download" else None
    files = [FakeAttachment(name, b" " if why == "silence" else b"x", error=error) for name in ("a.ogg", "b.ogg")]
    alone = _message(*files)
    await bot.on_message(alone)
    assert alone.channel.sent == [NOT_HEARD] and bot.service.sent == []

    with_text = _message(*files, FakeAttachment("notes.pdf"), text="hi")
    await bot.on_message(with_text)
    assert with_text.channel.sent == [NOT_HEARD]
    assert [turn["text"] for turn in bot.service.sent] == ["hi\n[attachment: notes.pdf (you cannot open it)]"]
    bot.bridge.stop_all_typing()


async def test_one_of_two_files_fails(tmp_path: Path, model: FakeModel) -> None:
    bot, message = _bot(tmp_path), _message(FakeAttachment(error=OSError()), FakeAttachment(data=b"two"))
    await bot.on_message(message)
    assert message.channel.sent == [NOT_HEARD]
    assert [turn["text"] for turn in bot.service.sent] == ["[voice note] two"]
    bot.bridge.stop_all_typing()


async def test_a_channel_that_refuses_everything(tmp_path: Path, model: FakeModel) -> None:
    bot, message = _bot(tmp_path), _message(FakeAttachment(error=OSError()))
    message.channel.refuses = True
    assert await _notes(bot).on_message(message)


async def test_one_at_a_time_with_typing_and_no_unload_meanwhile(tmp_path: Path, model: FakeModel) -> None:
    now = [1000.0]
    bot = _bot(tmp_path)
    notes = VoiceNotes(bot, AppConfig, clock=lambda: now[0])
    model.gate.clear()
    first, second = _message(FakeAttachment(data=b"one")), _message(FakeAttachment(data=b"two"))
    tasks = [asyncio.create_task(notes.on_message(message)) for message in (first, second)]
    await _until(model.started.is_set)
    assert first.channel.typing_now == second.channel.typing_now == 1
    now[0] += 10 * UNLOAD_AFTER_S
    notes.unload_if_idle()
    assert notes.whisper.loaded is model
    model.gate.set()
    assert await asyncio.gather(*tasks) == [True, True]
    assert [turn["text"] for turn in bot.service.sent] == ["[voice note] one", "[voice note] two"]
    assert model.most_at_once == 1 and len(model.made) == 1  # type: ignore[attr-defined]

    now[0] += UNLOAD_AFTER_S - 1
    notes.unload_if_idle()
    assert notes.whisper.loaded is model
    now[0] += 1
    notes.unload_if_idle()
    assert notes.whisper.loaded is None
    bot.bridge.stop_all_typing()
    await asyncio.sleep(0.01)
    assert first.channel.typing_now == second.channel.typing_now == 0


async def test_the_model_of_a_call_is_used_and_survives_leaving(tmp_path: Path, model: FakeModel) -> None:
    bot, in_call = _bot(tmp_path), FakeModel()
    bot.bridge.voice.receiver.whisper._model = in_call
    in_call.gate.clear()
    task = asyncio.create_task(bot.on_message(_message(FakeAttachment())))
    await _until(in_call.started.is_set)
    bot.bridge.voice.receiver.whisper.unload()  # the bot leaves the call
    in_call.gate.set()
    await task
    assert [turn["text"] for turn in bot.service.sent] == ["[voice note] hello there"]
    assert model.made == [] and _notes(bot).whisper.loaded is None  # type: ignore[attr-defined]
    bot.bridge.stop_all_typing()


async def test_closing_unloads_and_ends_a_transcription(
    tmp_path: Path, model: FakeModel, monkeypatch: pytest.MonkeyPatch
) -> None:
    bot, checks = _bot(tmp_path), []
    notes = _notes(bot)
    monkeypatch.setattr(voice_notes, "CHECK_INTERVAL_S", 0.001)
    monkeypatch.setattr(notes, "unload_if_idle", lambda: checks.append(1))
    loop = asyncio.create_task(bot._loops[0]())
    await _until(lambda: checks)
    model.gate.clear()
    message = _message(FakeAttachment(), text="hi")
    task = asyncio.create_task(bot.on_message(message))
    await _until(model.started.is_set)
    loop.cancel()
    await asyncio.gather(loop, return_exceptions=True)
    assert notes.whisper.loaded is None
    model.gate.set()
    await task
    assert bot.service.sent == [] and message.channel.sent == []


def test_a_stopped_transcription_ends_between_two_segments() -> None:
    answers = iter([False, True])
    text = Whisper("base.en").transcribe_file(b"one two three", model=FakeModel(), stopped=lambda: next(answers))
    assert text == "one"


async def test_what_is_said_in_one_of_several_missed_messages(tmp_path: Path, model: FakeModel) -> None:
    bot = _bot(tmp_path)
    picture = FakeAttachment("a.png", mime="image/png")
    assert await bot._read_files(_message(FakeAttachment(), picture)) == ("[voice note] hello there", [picture])  # noqa: SLF001
    assert await bot._read_files(_message(picture)) == ("", [picture])  # noqa: SLF001
    model.broken = True
    said, left = await bot._read_files(_message(FakeAttachment()))  # noqa: SLF001
    assert "could not make out" in said and left == [] and bot.bridge.channel.sent == []
