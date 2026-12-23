"""Phase 14: hosted mode, the fastembed embedder, Whisper's life in memory, and start_hosted.sh. Offline."""

from __future__ import annotations

import asyncio
import importlib.util
import logging
import os
from pathlib import Path
import shutil
import signal
import subprocess
import sys
import threading
import types
from typing import Any

import pytest

pytest.importorskip("discord")

from core import memory as memory_module  # noqa: E402
from core.config import AppConfig, is_hosted, load_config, save_config  # noqa: E402
from core.keys import stored_secret  # noqa: E402
from core.memory import MemoryStore  # noqa: E402
from core.process_control import stop_on_ctrl_break  # noqa: E402
from discord_bot import bot as bot_module, bridge_screen as screen_part  # noqa: E402
from discord_bot.bridge import Bridge  # noqa: E402
from discord_bot.bridge_screen import NOT_WHEN_HOSTED  # noqa: E402
from discord_bot.client import NeuroBot  # noqa: E402
from discord_bot.config import BotConfigError, DiscordConfig, load_discord_config  # noqa: E402
from tests.test_discord_bot import (  # noqa: E402
    CHANNEL_ID, OWNER_ID, TWO_CHANNELS, FakeChannel, FakeService, _message,
)

REPO = Path(__file__).resolve().parents[1]
OWNER = types.SimpleNamespace(id=OWNER_ID, display_name="Ric")


@pytest.fixture(autouse=True)
def _no_override(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("NEURO_HOSTED", raising=False)


def _config(tmp_path: Path, text: str) -> Path:
    path = tmp_path / "config.toml"
    path.write_text(text, encoding="utf-8")
    return path


# ------------------------------------------------------------- the setting


@pytest.mark.parametrize(
    ("mode", "env", "hosted"),
    [("local", None, False), ("hosted", None, True), ("local", "1", True), ("hosted", "0", False), ("hosted", "", True)],
)
def test_mode_and_override(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, mode: str, env: str | None,
                           hosted: bool) -> None:
    if env is not None:
        monkeypatch.setenv("NEURO_HOSTED", env)
    path = _config(tmp_path, f'[deployment]\nmode = "{mode}"\n')
    assert load_config(path).deployment.hosted is hosted
    assert is_hosted(path) is hosted
    assert load_discord_config(path).hosted is hosted


def test_an_unknown_mode_is_refused(tmp_path: Path) -> None:
    with pytest.raises(ValueError, match="mode must be one of"):
        load_config(_config(tmp_path, '[deployment]\nmode = "cloud"\n'))


def test_hosted_settings(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    path = _config(tmp_path, '[discord]\nvoice_listen = "owner"\n[backup]\nkeep = 14\ninclude_config = true\n')
    local = load_config(path)
    assert (local.discord.voice_listen, local.backup.keep, local.backup.include_config) == ("owner", 14, True)

    monkeypatch.setenv("NEURO_HOSTED", "1")
    hosted = load_config(path)
    assert (hosted.discord.voice_listen, hosted.backup.keep, hosted.backup.include_config) == ("off", 7, False)
    assert load_discord_config(path).listen_mode == "off"

    path = _config(tmp_path, '[discord]\nowner_user_id = 7\n[deployment]\nvoice_listen = "owner"\n[backup]\nkeep = 3\n')
    assert load_discord_config(path).listen_mode == "owner"  # turned on for the host
    assert load_config(path).backup.keep == 3
    assert load_config(tmp_path / "missing.toml").deployment.hosted  # the variable is enough


def test_saving_does_not_write_the_mode(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    path = _config(tmp_path, '[deployment]\nmode = "local"\n')
    monkeypatch.setenv("NEURO_HOSTED", "1")
    save_config(load_config(path), path)
    monkeypatch.delenv("NEURO_HOSTED")
    assert not is_hosted(path)


def test_the_committed_config_is_local() -> None:
    config = load_config(REPO / "config.toml")
    assert config.deployment.mode == "local" and config.deployment.voice_listen == "off"


def test_the_keyring_is_not_asked_when_hosted(monkeypatch: pytest.MonkeyPatch) -> None:
    asked: list[str] = []
    fake = types.ModuleType("keyring")
    fake.get_password = lambda service, _user: asked.append(service) or " key "  # type: ignore[attr-defined]
    monkeypatch.setitem(sys.modules, "keyring", fake)
    assert stored_secret("neuro-chat", "api_key") == "key"
    monkeypatch.setenv("NEURO_HOSTED", "1")
    assert stored_secret("neuro-chat", "api_key") == "" and asked == ["neuro-chat"]
    monkeypatch.setitem(sys.modules, "keyring", None)  # not installed
    assert stored_secret("neuro-chat", "api_key") == ""
    monkeypatch.delenv("NEURO_HOSTED")
    assert stored_secret("neuro-chat", "api_key") == ""


# ---------------------------------------------------------- no screenshots


@pytest.fixture
def no_screen(monkeypatch: pytest.MonkeyPatch) -> None:
    def capture() -> bytes:
        raise AssertionError("the screen was captured")

    monkeypatch.setattr(screen_part, "capture_primary_png", capture)
    monkeypatch.setitem(sys.modules, "mss", None)


def _bridge(**config: Any) -> tuple[Bridge, FakeChannel, Any]:
    config = {"chat_channel_id": CHANNEL_ID, "channels": TWO_CHANNELS, "owner_user_id": OWNER_ID, "hosted": True, **config}
    bridge = Bridge(DiscordConfig(**config), service := FakeService())
    bridge.channel, bridge.bot_user_id = (channel := FakeChannel()), 999
    return bridge, channel, service


async def test_screen_commands_say_that_they_are_not_available(no_screen: None) -> None:
    bridge, channel, service = _bridge()
    answers: list[str] = []

    async def respond(text: str) -> None:
        answers.append(text)

    await bridge.screenshot(OWNER, channel, None, respond)
    await bridge.watch_on(OWNER, channel, respond)
    await bridge.watch_off(OWNER, respond)
    await respond(await bridge.watch_status_text())
    assert answers == [NOT_WHEN_HOSTED] * 4 and "hosted mode" in NOT_WHEN_HOSTED
    assert not bridge.watch.running and service.sent == []


async def test_a_trigger_phrase_is_normal_text(no_screen: None, caplog: pytest.LogCaptureFixture) -> None:
    caplog.set_level(logging.INFO)
    bridge, channel, service = _bridge(log_voice_transcripts=False)
    await bridge.on_message(_message("look at my screen", channel=channel))
    await bridge.on_speech(OWNER_ID, "Ric", "look at my screen")
    assert [(turn["text"], turn["image"]) for turn in service.sent] == [("look at my screen", None)] * 2
    assert caplog.text.count("not available in hosted mode") == 2
    bridge.stop_all_typing()


@pytest.mark.parametrize(
    ("hosted", "voice", "found", "warned"),
    [(True, True, None, True), (True, True, "/bin/ffmpeg", False), (True, False, None, False), (False, True, None, False)],
)
async def test_missing_ffmpeg_is_logged_at_the_start(
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture, hosted: bool, voice: bool, found: str | None,
    warned: bool,
) -> None:
    class Bot:
        exit_code = 0

        def __init__(self, *_args: Any) -> None: ...
        async def __aenter__(self) -> None: ...
        async def __aexit__(self, *_exc: Any) -> None: ...
        async def start(self, _token: str) -> None: ...

    config = DiscordConfig(guild_id=1, chat_channel_id=2, owner_user_id=3, voice_enabled=voice, hosted=hosted)
    monkeypatch.setattr(bot_module, "load_discord_config", lambda _path: config)
    monkeypatch.setattr(bot_module, "resolve_token", lambda: "t")
    monkeypatch.setattr(bot_module, "NeuroBot", Bot)
    monkeypatch.setattr(bot_module.shutil, "which", lambda _name: found)
    assert await bot_module.run() == 0
    assert ("voice send will join silently" in caplog.text) is warned


# ------------------------------------------------------------------ memory


async def test_the_message_cache_is_small() -> None:
    bot = NeuroBot(DiscordConfig(guild_id=1, chat_channel_id=CHANNEL_ID), FakeService())  # type: ignore[arg-type]
    assert bot._connection.max_messages == 50  # noqa: SLF001


def _fake_fastembed(monkeypatch: pytest.MonkeyPatch) -> list[dict[str, Any]]:
    import numpy as np

    made: list[dict[str, Any]] = []

    class TextEmbedding:
        embedding_size = 384

        def __init__(self, **options: Any) -> None:
            made.append(options)

        def embed(self, texts: list[str]) -> Any:
            for text in texts:
                vector = np.zeros(384, dtype=np.float32)
                vector[0 if "coffee" in text else 1] = 1
                yield vector

    module = types.ModuleType("fastembed")
    module.TextEmbedding = TextEmbedding  # type: ignore[attr-defined]
    monkeypatch.setitem(sys.modules, "fastembed", module)
    return made


def test_fastembed_is_loaded_on_first_use(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    made = _fake_fastembed(monkeypatch)
    config = AppConfig()
    config.memory.model_cache_dir = "models"
    store = MemoryStore(config, base_dir=tmp_path)
    try:
        assert made == []
        store.add_fact("likes coffee")
        store.add_fact("plays chess")
        assert [r["content"] for r in store.retrieve("coffee?", top_k=1)] == ["likes coffee"]
    finally:
        store.close()
    assert made == [{"model_name": "sentence-transformers/all-MiniLM-L6-v2", "threads": 1, "cache_dir": "models"}]
    assert capsys.readouterr().err.count("embedder: fastembed (384d)") == 1


def test_without_fastembed_an_installed_sentence_transformers_is_used(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setitem(sys.modules, "fastembed", None)
    monkeypatch.setattr(memory_module, "_load_sentence_transformer", lambda name: (name, 384))
    assert memory_module._default_load_embedder("all-MiniLM-L6-v2") == ("all-MiniLM-L6-v2", 384)
    monkeypatch.undo()
    monkeypatch.setitem(sys.modules, "fastembed", None)
    monkeypatch.setitem(sys.modules, "sentence_transformers", None)
    with pytest.raises(RuntimeError, match="needs fastembed"):
        memory_module._default_load_embedder("all-MiniLM-L6-v2")


# From the real sentence-transformers model: the first eight of 384 numbers for this text.
KNOWN_TEXT = "The cat sleeps on the warm windowsill."
KNOWN_START = [0.107489, -0.01125, -0.033663, 0.145238, -0.040093, 0.034265, 0.002619, -0.016573]


def _model_is_cached() -> bool:
    cache = os.environ.get("FASTEMBED_CACHE_PATH")
    return bool(cache) and importlib.util.find_spec("fastembed") is not None and any(Path(cache).rglob("model.onnx"))


@pytest.mark.skipif(not _model_is_cached(), reason="needs fastembed, and its model in $FASTEMBED_CACHE_PATH")
def test_the_real_model_gives_the_vectors_that_are_in_old_databases(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("HF_HUB_OFFLINE", "1")
    embed, dim = memory_module._default_load_embedder("all-MiniLM-L6-v2")
    vector = embed(KNOWN_TEXT)
    assert dim == len(vector) == 384
    assert vector[:8] == pytest.approx(KNOWN_START, abs=1e-4)


# ----------------------------------------------------------------- Whisper


@pytest.fixture
def whisper_models(monkeypatch: pytest.MonkeyPatch) -> list[tuple[str, dict[str, Any]]]:
    pytest.importorskip("audioop")
    made: list[tuple[str, dict[str, Any]]] = []

    class WhisperModel:
        def __init__(self, name: str, **options: Any) -> None:
            made.append((name, options))

    module = types.ModuleType("faster_whisper")
    module.WhisperModel = WhisperModel  # type: ignore[attr-defined]
    monkeypatch.setitem(sys.modules, "faster_whisper", module)
    return made


class FakeListener:
    """A voice client that can listen."""

    listening = False

    def listen(self, _sink: Any, *, after: Any = None) -> None:
        self.listening = True

    def is_listening(self) -> bool:
        return self.listening

    def stop_listening(self) -> None:
        self.listening = False

    def is_playing(self) -> bool:
        return False


async def _until(check: Any) -> None:
    async with asyncio.timeout(5):
        while not check():
            await asyncio.sleep(0.005)


@pytest.mark.parametrize(("hosted", "threads"), [(True, {"cpu_threads": 1}), (False, {})])
async def test_whisper_is_in_memory_only_during_a_call(
    whisper_models: list[Any], monkeypatch: pytest.MonkeyPatch, hosted: bool, threads: dict[str, int]
) -> None:
    from discord_bot import voice_receive

    async def on_speech(*_args: Any) -> None: ...

    monkeypatch.setattr(voice_receive, "make_sink", lambda *_args: None)
    config = DiscordConfig(chat_channel_id=1, owner_user_id=OWNER_ID, whisper_model="tiny.en", hosted=hosted)
    receiver = voice_receive.VoiceReceiver(config, on_speech)
    assert whisper_models == []
    for joined in (1, 2):
        receiver.start(FakeListener())
        await _until(lambda: receiver.whisper._model is not None)
        assert len(whisper_models) == joined
        receiver.stop()
        assert receiver.whisper._model is None
    assert whisper_models[0] == ("tiny.en", {"local_files_only": True, "device": "cpu", "compute_type": "int8", **threads})


async def test_whisper_is_never_loaded_when_nobody_is_listened_to(whisper_models: list[Any]) -> None:
    from discord_bot.voice_receive import VoiceReceiver

    async def on_speech(*_args: Any) -> None: ...

    receiver = VoiceReceiver(DiscordConfig(chat_channel_id=1, owner_user_id=OWNER_ID, voice_listen="off"), on_speech)
    assert receiver.connect_options() == {"self_deaf": True}
    receiver.start(types.SimpleNamespace())  # a plain voice client: it cannot listen
    await asyncio.sleep(0.02)
    receiver.stop()
    assert whisper_models == []


def test_a_model_that_arrives_after_leaving_is_not_kept(monkeypatch: pytest.MonkeyPatch) -> None:
    pytest.importorskip("audioop")
    from discord_bot.voice_receive import Whisper

    loading, left = threading.Event(), threading.Event()

    def slow_model(*_args: Any, **_options: Any) -> object:
        loading.set()
        assert left.wait(5)
        return object()

    monkeypatch.setitem(sys.modules, "faster_whisper", types.SimpleNamespace(WhisperModel=slow_model))
    whisper = Whisper("base.en")
    thread = threading.Thread(target=whisper.load)
    thread.start()
    assert loading.wait(5)
    whisper.unload()
    left.set()
    thread.join(5)
    assert whisper._model is None


def test_whisper_goes_online_only_for_a_model_that_is_not_there(monkeypatch: pytest.MonkeyPatch) -> None:
    pytest.importorskip("audioop")
    from discord_bot.voice_receive import Whisper

    asked: list[bool] = []

    def make(_name: str, *, local_files_only: bool = False, **_options: Any) -> str:
        asked.append(local_files_only)
        if local_files_only:
            raise FileNotFoundError("not in the cache")
        return "model"

    monkeypatch.setitem(sys.modules, "faster_whisper", types.SimpleNamespace(WhisperModel=make))
    assert Whisper("base.en").load() == "model" and asked == [True, False]


def test_whisper_model_setting(tmp_path: Path) -> None:
    ids = "[discord]\nguild_id = 1\nchat_channel_id = 2\n"
    assert load_discord_config(_config(tmp_path, ids)).whisper_model == "base.en"
    config = load_discord_config(_config(tmp_path, ids + 'whisper_model = "tiny.en"\n'))
    config.validate()
    assert config.whisper_model == "tiny.en"
    with pytest.raises(BotConfigError, match="whisper_model"):
        load_discord_config(_config(tmp_path, ids + 'whisper_model = "large-v3"\n')).validate()


# -------------------------------------------------- requirements, start script


def test_hosted_requirements() -> None:
    lines = (REPO / "requirements-hosted.txt").read_text(encoding="utf-8").splitlines()
    wanted = [line.split("#")[0].strip().lower() for line in lines if line.split("#")[0].strip()]
    bot = (REPO / "discord_bot" / "requirements.txt").read_text(encoding="utf-8").lower().split()
    pins = [line for line in wanted if "==" in line]
    assert {"discord.py[voice]==2.7.1", "davey==0.1.7"} <= set(pins) <= set(bot)  # never two sets of pins
    names = " ".join(wanted)
    for excluded in ("torch", "sentence-transformers", "textual", "pyperclip", "mss", "pillow", "keyring", "pystray"):
        assert excluded not in names
    assert "sentence-transformers>" not in (REPO / "pyproject.toml").read_text(encoding="utf-8")


def test_sigterm_stops_like_ctrl_c_outside_windows(monkeypatch: pytest.MonkeyPatch) -> None:
    before = {number: signal.getsignal(number) for number in (signal.SIGINT, signal.SIGTERM)}
    monkeypatch.delattr(signal, "SIGBREAK", raising=False)
    try:
        signal.signal(signal.SIGINT, signal.SIG_IGN)  # how a shell script starts a background job
        stop_on_ctrl_break()
        with pytest.raises(KeyboardInterrupt):
            signal.raise_signal(signal.SIGTERM)
    finally:
        for number, handler in before.items():
            signal.signal(number, handler)


def _bash() -> str | None:
    if sys.platform != "win32":
        return shutil.which("bash")
    git = shutil.which("git")  # not `which bash`: that can be the one of WSL
    found = [p / "bin" / "bash.exe" for p in Path(git).parents] if git else []
    return next((str(p) for p in found if p.exists()), None)


BASH = _bash()
FAKE_PYTHON = r"""#!/usr/bin/env bash
# Stands in for Python: the service and the bot only write down what happens to them.
log() { echo "$*" >> events.log; }
case "$*" in
    *version_info*) exit "${FAKE_VERSION_EXIT:-0}" ;;
    *find_service*) [ -f ready ]; exit ;;
    *core.companion_service*) name=service; code="${SERVICE_EXIT:-}" ;;
    *discord_bot.bot*) name=bot; code="${BOT_EXIT:-}" ;;
esac
log "$name started hosted=$NEURO_HOSTED"
echo "$name stdout"
[ -n "$code" ] && exit "$code"
trap 'log "$name stopped"; exit 0' TERM
[ "$name" = service ] && touch ready
while :; do sleep 0.05; done
"""


def _run_script(tmp_path: Path, command: str = "bash start_hosted.sh", **env: str) -> tuple[int, list[str], str]:
    shutil.copy(REPO / "start_hosted.sh", tmp_path)
    (tmp_path / "python").write_text(FAKE_PYTHON, encoding="utf-8", newline="\n")
    (tmp_path / "python").chmod(0o755)
    done = subprocess.run([BASH, "-c", command], cwd=tmp_path, env={**os.environ, "PYTHON": "./python", **env},
                          capture_output=True, text=True, timeout=40)
    log = tmp_path / "events.log"
    return done.returncode, log.read_text(encoding="utf-8").splitlines() if log.exists() else [], done.stdout + done.stderr


@pytest.mark.skipif(BASH is None, reason="needs bash")
class TestStartScript:
    def test_it_has_unix_line_endings(self) -> None:
        assert b"\r" not in (REPO / "start_hosted.sh").read_bytes()

    def test_when_the_bot_ends_the_service_is_stopped(self, tmp_path: Path) -> None:
        code, events, output = _run_script(tmp_path, BOT_EXIT="3")
        assert code == 3
        assert events == ["service started hosted=1", "bot started hosted=1", "service stopped"]
        assert "bot stdout" in output and "service stdout" not in output  # the service prints its token there

    def test_when_the_host_stops_it_both_are_stopped(self, tmp_path: Path) -> None:
        code, events, _ = _run_script(
            tmp_path,
            "bash start_hosted.sh & script=$!; until grep -q 'bot started' events.log 2>/dev/null; do sleep 0.05; done; "
            "sleep 0.3; kill -TERM $script; wait $script",
        )
        assert code == 143
        assert sorted(events[2:]) == ["bot stopped", "service stopped"]

    def test_the_bot_is_not_started_without_the_service(self, tmp_path: Path) -> None:
        code, events, output = _run_script(tmp_path, SERVICE_EXIT="1")
        assert code == 1 and events == ["service started hosted=1"]
        assert "did not start" in output

    def test_another_python_version_is_refused(self, tmp_path: Path) -> None:
        code, events, output = _run_script(tmp_path, FAKE_VERSION_EXIT="1")
        assert code == 1 and events == [] and "must be Python 3.12" in output
