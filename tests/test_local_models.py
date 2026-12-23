"""The models that run on this PC: the embedder, and Whisper's life in memory. Offline."""

from __future__ import annotations

import asyncio
import importlib.util
import os
from pathlib import Path
import re
import sys
import threading
import types
from typing import Any

import pytest

pytest.importorskip("discord")

from core import memory as memory_module  # noqa: E402
from core.config import AppConfig  # noqa: E402
from core.memory import MemoryStore  # noqa: E402
from discord_bot.client import NeuroBot  # noqa: E402
from discord_bot.config import BotConfigError, DiscordConfig, load_discord_config  # noqa: E402

CHANNEL_ID, OWNER_ID = 42, 7

REPO = Path(__file__).resolve().parents[1]

def _config(tmp_path: Path, text: str) -> Path:
    path = tmp_path / "config.toml"
    path.write_text(text, encoding="utf-8")
    return path


# ------------------------------------------------------------------ memory


async def test_the_message_cache_is_small() -> None:
    bot = NeuroBot(DiscordConfig(guild_id=1, chat_channel_id=CHANNEL_ID), object())  # type: ignore[arg-type]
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


async def test_whisper_is_in_memory_only_during_a_call(
    whisper_models: list[Any], monkeypatch: pytest.MonkeyPatch
) -> None:
    from discord_bot import voice_receive

    async def on_speech(*_args: Any) -> None: ...

    monkeypatch.setattr(voice_receive, "make_sink", lambda *_args: None)
    config = DiscordConfig(chat_channel_id=1, owner_user_id=OWNER_ID, whisper_model="tiny.en")
    receiver = voice_receive.VoiceReceiver(config, on_speech)
    assert whisper_models == []
    for joined in (1, 2):
        receiver.start(FakeListener())
        await _until(lambda: receiver.whisper._model is not None)
        assert len(whisper_models) == joined
        receiver.stop()
        assert receiver.whisper._model is None
    assert whisper_models[0] == ("tiny.en", {"local_files_only": True, "device": "cpu", "compute_type": "int8"})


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


def test_torch_is_no_dependency() -> None:
    for name in ("pyproject.toml", "service/requirements.txt", "discord_bot/requirements.txt"):
        assert not re.search(r"^[^#]*(torch|sentence-transformers)\b", (REPO / name).read_text(encoding="utf-8"), re.MULTILINE), name
