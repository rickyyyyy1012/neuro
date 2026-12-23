"""Phase 8b: the bot listens in a call. Offline: voice_recv, davey, Opus and Whisper are fakes."""

from __future__ import annotations

import array
import asyncio
import contextlib
import math
from pathlib import Path
import sys
import types
from typing import Any

import pytest

discord = pytest.importorskip("discord")
pytest.importorskip("audioop")

from discord_bot import bridge_screen as screen_part, voice_receive as receive_module  # noqa: E402
from discord_bot.bridge import Bridge  # noqa: E402
from discord_bot.config import BotConfigError, DiscordConfig, load_discord_config  # noqa: E402
from discord_bot.messages import posted_for  # noqa: E402
from discord_bot.voice_receive import FrameDecoder, Segmenter, VoiceReceiver, decrypt, make_sink  # noqa: E402

CHAT_ID, OWNER_ID, GUEST_ID = 42, 7, 8
FRAME_S = 0.02


def _tone(seconds: float, amplitude: int = 3000) -> bytes:
    n = int(seconds * 16000)
    return array.array("h", (int(amplitude * math.sin(2 * math.pi * 440 * i / 16000)) for i in range(n))).tobytes()


LOUD, QUIET = _tone(FRAME_S), _tone(FRAME_S, 20)


def _feed(segmenter: Segmenter, frame: bytes, seconds: float) -> list[bytes]:
    fed = [segmenter.feed(frame) for _ in range(round(seconds / FRAME_S))]
    return [s for s in fed if s is not None]


def _seconds(pcm: bytes) -> float:
    return len(pcm) / 32000


# ------------------------------------------------------------ audio maths


class FakeOpus:
    """48 kHz stereo frames with a constant left and right level."""

    def __init__(self, left: int = 1000, right: int = 3000) -> None:
        self.frame = array.array("h", [left, right] * 960).tobytes()
        self.calls: list[bytes | None] = []

    def decode(self, data: bytes | None, *, fec: bool = False) -> bytes:
        self.calls.append(data)
        return self.frame


def test_stereo_48k_becomes_mono_16k() -> None:
    decoder = FrameDecoder(FakeOpus())
    pcm = b"".join(decoder.decode(b"x", n * 960)[0] for n in range(50))
    samples = array.array("h", pcm)
    assert abs(len(samples) - 16000) <= 1  # one second
    assert set(samples[1:]) == {2000}  # the mean of both channels


def test_pauses_are_measured_in_rtp_time_even_when_it_wraps() -> None:
    decoder = FrameDecoder(opus := FakeOpus())
    start = 2**32 - 960
    assert decoder.decode(b"a", start)[1] == 0.0  # nothing came before
    assert decoder.decode(b"b", 0)[1] == 0.0  # the next frame, after the wrap
    assert decoder.decode(b"c", 960 + 48000)[1] == 1.0
    assert decoder.decode(b"late", 960)[1] == 0.0  # never negative
    decoder.decode(None, 1920)
    assert opus.calls[-1] is None  # a lost packet: Opus conceals it


# -------------------------------------------------------------- sentences


def test_silence_ends_a_sentence_once() -> None:
    segmenter = Segmenter()
    assert _feed(segmenter, QUIET, 2) == [] and not segmenter.active
    assert _feed(segmenter, LOUD, 1) == [] and segmenter.active
    assert _feed(segmenter, QUIET, 0.5) == []  # a short pause
    assert _feed(segmenter, LOUD, 0.5) == []
    sentence, = _feed(segmenter, QUIET, 3)
    assert _seconds(sentence) == pytest.approx(0.2 + 1 + 0.5 + 0.5 + 0.6, abs=0.03)  # with 0.2 s from before it


def test_a_gap_without_packets_is_silence_too() -> None:
    segmenter = Segmenter()
    _feed(segmenter, LOUD, 0.5)
    assert segmenter.feed(LOUD, gap_s=0.3) is None and segmenter.active  # same sentence, pause kept
    assert _seconds(segmenter.feed(LOUD, gap_s=5) or b"") == pytest.approx(0.5 + 0.3 + 0.02 + 0.6, abs=0.03)
    assert segmenter.active  # the frame after the gap starts the next one


def test_clicks_are_dropped_and_long_speech_is_cut() -> None:
    segmenter = Segmenter()
    _feed(segmenter, LOUD, 0.2)
    assert _feed(segmenter, QUIET, 1) == [] and not segmenter.active
    parts = _feed(segmenter, LOUD, 31)
    assert [round(_seconds(p)) for p in parts] == [15, 15]


# --------------------------------------------------------------- decrypting


@pytest.fixture
def libraries(monkeypatch: pytest.MonkeyPatch) -> None:
    """Stand-ins for the packages that only the bot's own environment has."""
    voice_recv = types.ModuleType("discord.ext.voice_recv")

    class AudioSink:
        voice_client: Any = None

    voice_recv.AudioSink = AudioSink  # type: ignore[attr-defined]
    voice_recv.VoiceRecvClient = FakeClient  # type: ignore[attr-defined]
    davey = types.ModuleType("davey")
    davey.MediaType = types.SimpleNamespace(audio="audio")  # type: ignore[attr-defined]
    davey.__version__ = "0.1.7"  # type: ignore[attr-defined]
    monkeypatch.setitem(sys.modules, "discord.ext.voice_recv", voice_recv)
    monkeypatch.setitem(sys.modules, "davey", davey)
    monkeypatch.setattr(discord, "__version__", "2.7.1")
    monkeypatch.setattr(discord.opus, "Decoder", FakeOpus)


class Panic(BaseException):
    """What a panic in Rust code looks like from Python."""


class FakeSession:
    def decrypt(self, user_id: int, media: str, frame: bytes) -> bytes:
        assert media == "audio"
        if frame == b"plain":
            raise ValueError("Failed to decrypt: UnencryptedWhenPassthroughDisabled")
        if frame == b"panic":
            raise Panic("boom")
        if not frame.startswith(b"enc:%d:" % user_id):
            raise ValueError("Failed to decrypt: NoValidCryptorFound")
        return frame.split(b":")[2]


class FakeClient:
    """A VoiceRecvClient: playing and listening are separate, but stop() ends both."""

    def __init__(self, protocol: int = 1) -> None:
        self._connection = types.SimpleNamespace(dave_protocol_version=protocol, dave_session=FakeSession())
        self.channel: Any = None
        self.playing = self.listening = False
        self.sink: Any = None
        self.after: Any = None

    def _get_id_from_ssrc(self, ssrc: int) -> int | None:
        return {1: OWNER_ID, 2: GUEST_ID}.get(ssrc)

    def listen(self, sink: Any, *, after: Any = None) -> None:
        self.listening, self.sink, self.after = True, sink, after
        sink.voice_client = self

    def is_listening(self) -> bool:
        return self.listening

    def stop_listening(self) -> None:
        self.listening = False

    def is_playing(self) -> bool:
        return self.playing

    def play(self, _source: Any) -> None:
        self.playing = True

    def stop_playing(self) -> None:
        self.playing = False

    def stop(self) -> None:
        self.playing = self.listening = False

    def is_connected(self) -> bool:
        return True

    async def disconnect(self, *, force: bool = False) -> None:
        assert not self.listening


@pytest.mark.usefixtures("libraries")
def test_decrypt() -> None:
    client = FakeClient()
    assert decrypt(client, OWNER_ID, b"enc:7:opus") == b"opus"
    assert decrypt(client, OWNER_ID, b"plain") == b"plain"  # sent without encryption, e.g. silence
    assert decrypt(client, OWNER_ID, b"enc:8:opus") is None  # someone else's key
    assert decrypt(client, OWNER_ID, b"panic") is None
    assert decrypt(FakeClient(protocol=0), OWNER_ID, b"enc:7:opus") == b"enc:7:opus"  # a call without E2EE


class Packet:
    def __init__(self, ssrc: int, data: bytes, *, lost: bool = False) -> None:
        self.ssrc, self.decrypted_data, self.timestamp, self.lost = ssrc, data, 0, lost

    def __bool__(self) -> bool:
        return not self.lost


def _user(user_id: int, name: str, bot: bool = False) -> Any:
    return types.SimpleNamespace(id=user_id, display_name=name, bot=bot)


@pytest.mark.usefixtures("libraries")
def test_the_sink_only_decodes_people_neuro_listens_to() -> None:
    heard: list[tuple[int, str]] = []

    def write(config: DiscordConfig, user: Any, packet: Packet) -> None:
        sink = make_sink(config, lambda user_id, name, pcm, gap: heard.append((user_id, name)))
        assert sink.wants_opus()
        sink.voice_client = FakeClient()
        sink.write(user, types.SimpleNamespace(packet=packet))

    owner_only = DiscordConfig(owner_user_id=OWNER_ID)
    everyone = DiscordConfig(voice_listen="everyone", voice_wake_word="neuro")
    write(owner_only, _user(OWNER_ID, "ricky"), Packet(1, b"enc:7:x"))
    write(owner_only, None, Packet(1, b"enc:7:x"))  # Discord has not told us the member yet
    write(owner_only, _user(OWNER_ID, "ricky"), Packet(1, b"", lost=True))
    assert heard == [(7, "ricky"), (7, "someone"), (7, "ricky")]
    heard.clear()
    write(owner_only, _user(GUEST_ID, "Alice"), Packet(2, b"enc:8:x"))
    write(owner_only, None, Packet(99, b"enc:7:x"))  # an unknown stream
    write(owner_only, _user(OWNER_ID, "ricky"), Packet(1, b"junk"))
    write(everyone, _user(9, "MusicBot", bot=True), Packet(2, b"enc:9:x"))
    write(owner_only, _user(OWNER_ID, "ricky"), None)  # type: ignore[arg-type]  # a bug must not end the listening
    assert heard == []
    write(everyone, _user(GUEST_ID, "Alice"), Packet(2, b"enc:8:x"))
    assert heard == [(8, "Alice")]


# ----------------------------------------------------------------- gating


@pytest.mark.parametrize(("listen", "wake", "owner_id", "mode", "owner_ok", "guest_ok"), [
    ("owner", "", OWNER_ID, "owner", True, False),
    ("owner", "", 0, "off", False, False),  # nobody is the owner
    ("owner", "computer", OWNER_ID, "owner", False, False),  # the wake word counts for the owner too
    ("owner", "NEURO", OWNER_ID, "owner", True, False),
    ("everyone", "neuro", 0, "everyone", True, True),
    ("everyone", "computer", OWNER_ID, "everyone", False, False),
    ("everyone", "", OWNER_ID, "off", False, False),
    ("off", "neuro", OWNER_ID, "off", False, False),
])
def test_who_may_talk_to_neuro(listen: str, wake: str, owner_id: int, mode: str, owner_ok: bool,
                               guest_ok: bool) -> None:
    config = DiscordConfig(voice_listen=listen, voice_wake_word=wake, owner_user_id=owner_id)
    assert config.listen_mode == mode and (config.listen_off_reason is None) is (mode != "off")
    assert config.accepts_speech(OWNER_ID, "Hey Neuro, hi") is owner_ok
    assert config.accepts_speech(GUEST_ID, "Hey Neuro, hi") is guest_ok


def test_voice_settings_are_loaded(tmp_path: Path) -> None:
    def load(body: str) -> DiscordConfig:
        path = tmp_path / "config.toml"
        path.write_text(f"[discord]\nguild_id = 1\nchat_channel_id = 42\n{body}\n", encoding="utf-8")
        return load_discord_config(path)

    config = load("")
    assert (config.voice_listen, config.voice_wake_word, config.voice_chat_id) == ("owner", "", "Companion")
    assert config.log_voice_transcripts and config.barge_in and not load("barge_in = false").barge_in
    config = load('voice_listen = "Everyone"\nvoice_wake_word = " neuro "\nvoice_chat_id = "Calls"\n'
                  "log_voice_transcripts = false")
    config.validate()
    assert (config.voice_listen, config.voice_wake_word, config.voice_chat_id) == ("everyone", "neuro", "Calls")
    assert not config.log_voice_transcripts
    with pytest.raises(BotConfigError, match="voice_listen must be one of"):
        load('voice_listen = "friends"').validate()


# --------------------------------------------------------------- receiver


class Rig:
    """A receiver with a clock we move and a Whisper that answers with ``says``."""

    def __init__(self, **config: Any) -> None:
        self.now = 100.0
        self.says = "hello there"
        self.transcribed: list[bytes] = []
        self.speech: list[tuple[int, str, str]] = []
        self.client = FakeClient()
        self.receiver = VoiceReceiver(
            DiscordConfig(**{"owner_user_id": OWNER_ID, **config}), self._on_speech, transcribe=self._transcribe,
            clock=lambda: self.now,
        )

    def _transcribe(self, pcm: bytes) -> str:
        self.transcribed.append(pcm)
        if self.says == "crash":
            raise RuntimeError("model")
        return self.says

    async def _on_speech(self, *said: Any) -> None:
        self.speech.append(said)

    def hear(self, seconds: float, user_id: int = OWNER_ID, name: str = "ricky", pcm: bytes = LOUD) -> None:
        for _ in range(round(seconds / FRAME_S)):
            self.now += FRAME_S
            self.receiver.hear(user_id, name, pcm)

    async def pause(self, seconds: float = 0.7) -> None:
        self.now += seconds
        self.receiver.tick()
        await self.settle()

    async def settle(self) -> None:
        for _ in range(20):
            await asyncio.sleep(0.005)


@pytest.fixture
async def rig(monkeypatch: pytest.MonkeyPatch, libraries: None):  # type: ignore[no-untyped-def]
    monkeypatch.setattr(receive_module, "TICK_S", 3600)  # tests call tick() themselves
    rigs: list[Rig] = []

    def make(**config: Any) -> Rig:
        rigs.append(Rig(**config))
        rigs[-1].receiver.start(rigs[-1].client)
        return rigs[-1]

    yield make
    for each in rigs:
        each.receiver.stop()


async def test_a_sentence_is_transcribed_once_when_the_packets_stop(rig: Any) -> None:
    r = rig()
    r.hear(1)
    await r.pause(0.3)
    assert r.transcribed == []  # still talking
    await r.pause()
    await r.pause()
    assert len(r.transcribed) == 1 and _seconds(r.transcribed[0]) == pytest.approx(1, abs=0.03)
    assert r.speech == [(OWNER_ID, "ricky", "hello there")]


async def test_the_times_of_a_turn_are_kept_until_its_answer(rig: Any) -> None:
    r = rig()
    before = receive_module.time.monotonic()
    r.hear(1)
    await r.pause()
    turn = r.receiver.take_turn()
    assert before <= turn.ended <= turn.heard <= receive_module.time.monotonic()
    assert r.receiver.take_turn() is None
    r.says = ""  # nothing understood: no turn
    r.hear(1)
    await r.pause()
    assert len(r.transcribed) == 2 and r.receiver.take_turn() is None


async def test_people_do_not_mix_and_the_wake_word_decides(rig: Any) -> None:
    r = rig(voice_listen="everyone", voice_wake_word="neuro")
    for _ in range(25):  # both talk at once
        r.hear(FRAME_S)
        r.hear(FRAME_S, GUEST_ID, "Alice")
    await r.pause()
    assert len(r.transcribed) == 2 and r.speech == []  # nobody said it
    r.says = "Neuro, are you there?"
    r.hear(0.5, GUEST_ID, "Alice")
    await r.pause()
    assert r.speech == [(GUEST_ID, "Alice", "Neuro, are you there?")]


async def test_talking_interrupts_and_is_heard_from_the_first_word(rig: Any) -> None:
    r = rig()
    r.client.playing = True
    r.hear(0.3)
    assert r.client.playing
    r.hear(0.2)
    assert not r.client.playing and r.client.listening
    r.hear(1)
    await r.pause()
    assert len(r.transcribed) == 1 and _seconds(r.transcribed[0]) == pytest.approx(1.5, abs=0.05)
    assert r.speech == [(OWNER_ID, "ricky", "hello there")]
    r.client.playing = True  # the next answer can be interrupted too
    r.hear(0.5)
    assert not r.client.playing


async def test_coughs_and_a_soft_echo_do_not_interrupt(rig: Any) -> None:
    r = rig()
    r.client.playing = True
    for _ in range(4):  # together more than BARGE_IN_S
        r.hear(0.3)
        await r.pause()
    r.hear(2, pcm=_tone(FRAME_S, 350))  # louder than SPEECH_RMS, softer than BARGE_RMS
    await r.pause()
    assert r.client.playing and r.transcribed == []
    r.client.playing = False
    await r.pause()
    r.hear(0.5)
    await r.pause()
    assert len(r.transcribed) == 1  # nothing is left over


async def test_a_sentence_that_goes_on_after_the_bot_is_heard_whole(rig: Any) -> None:
    r = rig()
    r.client.playing = True
    r.hear(0.3)
    r.client.playing = False  # finished by itself
    r.hear(0.7)
    await r.pause()
    assert len(r.transcribed) == 1 and _seconds(r.transcribed[0]) == pytest.approx(1, abs=0.05)


async def test_with_everyone_nobody_interrupts(rig: Any) -> None:
    r = rig(voice_listen="everyone", voice_wake_word="neuro")
    r.client.playing = True
    r.hear(2)
    await r.pause()
    assert r.client.playing and r.transcribed == []


async def test_without_barge_in_what_it_hears_while_speaking_is_dropped(rig: Any) -> None:
    r = rig(barge_in=False)
    r.client.playing = True
    r.hear(2)
    r.client.playing = False
    r.hear(0.16)  # the echo tail
    await r.pause()
    assert r.transcribed == []
    r.hear(0.5)
    await r.pause()
    assert len(r.transcribed) == 1 and _seconds(r.transcribed[0]) == pytest.approx(0.5, abs=0.05)

    r.client.playing = True  # nobody makes a sound while it speaks: the tail still counts from the end
    await r.pause(5)
    r.client.playing = False
    r.hear(0.1)
    assert not r.receiver._people[OWNER_ID][1].active  # noqa: SLF001


async def test_a_failed_or_empty_transcript_does_not_end_the_listening(
    rig: Any, caplog: pytest.LogCaptureFixture
) -> None:
    r = rig()
    for says in ("crash", "", "fine"):
        r.says = says
        r.hear(0.5)
        await r.pause()
    assert [s[2] for s in r.speech] == ["fine"] and "could not handle speech from the call (RuntimeError)" in caplog.text


async def test_stopping(rig: Any, caplog: pytest.LogCaptureFixture) -> None:
    r = rig()
    r.hear(1)
    r.receiver.stop()
    assert not r.client.listening
    r.hear(1)
    await r.pause()
    assert r.transcribed == []
    r.client.after(None)
    assert caplog.text == ""
    r.client.after(OSError())
    assert "stopped listening (OSError)" in caplog.text


@pytest.mark.usefixtures("libraries")
def test_it_only_listens_with_the_versions_it_was_tested_with(monkeypatch: pytest.MonkeyPatch) -> None:
    receiver = Rig().receiver
    assert receiver.problem() is None and receiver.connect_options() == {"self_deaf": False, "cls": FakeClient}
    sys.modules["davey"].__version__ = "0.2.0"  # type: ignore[attr-defined]
    assert "needs discord.py 2.7.1 and davey 0.1.7" in (receiver.problem() or "")
    assert receiver.connect_options() == {"self_deaf": True}
    monkeypatch.setitem(sys.modules, "davey", None)
    assert "davey is not installed" in (receiver.problem() or "")
    assert Rig(voice_listen="off").receiver.connect_options() == {"self_deaf": True}


# ----------------------------------------------------------------- bridge


class FakeService:
    def __init__(self) -> None:
        self.sent: list[dict[str, Any]] = []
        self.up = True

    async def send_chat(self, text: str, **kw: Any) -> Any:
        if self.up:
            self.sent.append({"text": text, **kw})
        return kw["request_id"] if self.up else None

    async def send_voice_state(self, *_state: Any) -> bool:
        return True


class FakeChannel:
    def __init__(self, channel_id: int = CHAT_ID) -> None:
        self.id = channel_id
        self.sent: list[str] = []

    def typing(self) -> Any:
        return contextlib.AsyncExitStack()  # does nothing; see test_discord_typing.py

    async def send(self, text: str) -> Any:
        self.sent.append(text)
        return types.SimpleNamespace(add_reaction=None)


class FakeVoiceChannel:
    def __init__(self) -> None:
        self.name, self.id = "General", 77
        self.guild = types.SimpleNamespace(me="me")
        self.options: dict[str, Any] = {}
        self.client = FakeClient()

    def permissions_for(self, _member: Any) -> Any:
        return types.SimpleNamespace(connect=True, speak=True)

    async def connect(self, **options: Any) -> FakeClient:
        self.options, self.client.channel = options, self
        return self.client


def _bridge(**config: Any) -> tuple[Bridge, FakeChannel, FakeService]:
    settings = {"guild_id": 1, "chat_channel_id": CHAT_ID, "owner_user_id": OWNER_ID, **config}
    bridge = Bridge(DiscordConfig(**settings), service := FakeService())
    bridge.channel = channel = FakeChannel()
    return bridge, channel, service


async def test_speech_is_posted_and_becomes_a_chat_turn() -> None:
    bridge, channel, service = _bridge()
    await bridge.on_speech(OWNER_ID, "ricky", "how are you?")
    assert channel.sent == ["**ricky (voice):** how are you?"]
    sent, = service.sent
    assert sent["text"] == "how are you?" and sent["source"] == "discord-voice" and sent["chat_id"] == "Companion"
    assert sent["speaker"] == {"id": "7", "name": "ricky", "is_owner": True} and sent["image"] is None
    # our own words are not echoed when the service announces them; the answer is posted
    await bridge.on_event({"type": "user_message", "source": "discord-voice", "text": "how are you?"})
    await bridge.on_event({"type": "reply", "reply": "fine", "display": "all", "input_source": "discord-voice",
                           "request_id": sent["request_id"]})
    assert channel.sent[1:] == ["fine"]
    service.up = False
    await bridge.on_speech(OWNER_ID, "ricky", "hello?")
    assert "isn't reachable" in channel.sent[-1]


async def test_the_transcript_can_be_left_out_and_the_chat_can_be_another_one() -> None:
    bridge, main, service = _bridge(log_voice_transcripts=False, voice_chat_id="Calls",
                                    channels={"42": "Companion", "43": "Calls"})
    calls = FakeChannel(43)
    bridge.channels = {43: calls}
    await bridge.on_speech(OWNER_ID, "ricky", "hi")
    assert main.sent == calls.sent == [] and service.sent[0]["chat_id"] == "Calls"
    await bridge.on_event({"type": "reply", "reply": "yo", "display": "all", "input_source": "discord-voice",
                           "request_id": service.sent[0]["request_id"]})
    assert calls.sent == ["yo"] and main.sent == []


async def test_only_the_owners_voice_can_trigger_a_screenshot(monkeypatch: pytest.MonkeyPatch) -> None:
    shots: list[int] = []
    monkeypatch.setattr(screen_part, "capture_primary_png", lambda: shots.append(1) or b"\x89PNG")
    bridge, _channel, service = _bridge(voice_listen="everyone", voice_wake_word="neuro")
    await bridge.on_speech(GUEST_ID, "Alice", "Neuro, look at my screen")
    await bridge.on_speech(OWNER_ID, "ricky", "Neuro, turn it off")
    assert shots == [] and [s["image"] for s in service.sent] == [None, None]
    await bridge.on_speech(OWNER_ID, "ricky", "Neuro, what's on my screen?")
    assert shots == [1] and service.sent[-1]["image"] == (b"\x89PNG", "image/png")

    def broken() -> bytes:
        raise screen_part.ScreenCaptureError("OSError")

    monkeypatch.setattr(screen_part, "capture_primary_png", broken)
    await bridge.on_speech(OWNER_ID, "ricky", "look at my screen")
    assert service.sent[-1]["image"] is None and "could not be taken" in service.sent[-1]["text"]


@pytest.mark.usefixtures("libraries")
async def test_joining_starts_listening_and_speaking_never_ends_it(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr("discord_bot.voice.discord.FFmpegPCMAudio", lambda stream, pipe: stream)
    bridge, _channel, _service = _bridge()
    voice_channel = FakeVoiceChannel()
    assert await bridge.join_voice(voice_channel) == "joined General"
    client = voice_channel.client
    assert voice_channel.options == {"self_deaf": False, "cls": FakeClient} and client.listening
    await bridge.voice.play_bytes(b"one")
    await bridge.voice.play_bytes(b"two")  # cuts off the first
    assert client.playing and client.listening
    await bridge.toggle_voice_mute()
    assert not client.playing and client.listening
    await bridge.leave_voice()
    assert not client.listening


@pytest.mark.usefixtures("libraries")
async def test_it_can_still_speak_if_listening_fails(caplog: pytest.LogCaptureFixture) -> None:
    bridge, _channel, _service = _bridge()
    voice_channel = FakeVoiceChannel()

    def refuse(*_a: Any, **_k: Any) -> None:
        raise discord.ClientException("Not connected to voice.")

    voice_channel.client.listen = refuse  # type: ignore[method-assign]
    assert await bridge.join_voice(voice_channel) == "joined General"
    assert "could not start listening" in caplog.text and bridge.voice.is_connected()
    await bridge.leave_voice()


def test_posted_for() -> None:
    assert posted_for("**ricky (voice):** hi\nthere") == ("ricky", "hi\nthere")
    assert posted_for("**ricky (terminal)** \u2014 hi") == ("ricky", "hi")
    assert posted_for("**bold** claim") is None
