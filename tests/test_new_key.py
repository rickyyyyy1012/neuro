"""F1: a new Gemini key is used at once, and the form says which key and provider are in use. No real store and no network."""

from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace
from typing import Any
from unittest.mock import patch

import pytest
from textual.widgets import Input, Select, Static

from core.config import AppConfig, load_config
from providers import gemini
from providers.fake import FakeProvider
from providers.gemini import GeminiProvider
from ui.chat import ChatApp


@pytest.fixture(autouse=True)
def store(monkeypatch: pytest.MonkeyPatch) -> dict[str, str]:
    """A credential store of our own. No environment variable, and a client that only knows its key."""
    from google import genai

    keys = {"key": "old"}
    monkeypatch.delenv(gemini.ENV_API_KEY, raising=False)
    monkeypatch.setattr("keyring.get_password", lambda _service, _name: keys.get("key"))
    monkeypatch.setattr("keyring.set_password", lambda _service, _name, value: keys.update(key=value))
    monkeypatch.setattr(genai, "Client", lambda api_key: SimpleNamespace(key=api_key))
    return keys


async def _save(path: Path, provider: Any, key: str = "", *, seen: list[str] | None = None) -> ChatApp:
    app = ChatApp(provider=provider, config=load_config(path), config_path=path)
    with patch("ui.chat.requests_today", return_value=0):
        async with app.run_test(size=(120, 40)) as pilot:
            await pilot.press("f1")
            await pilot.pause()
            if seen is not None:
                seen += [str(app.screen.query_one("#api-key-status", Static).render()), app.screen.query_one("#provider-select", Select).value]
            app.screen.query_one("#api-key-input", Input).value = key
            await pilot.press("ctrl+s")
            await pilot.pause()
            if seen is not None:
                seen += [note.message for note in app._notifications]  # noqa: SLF001
    return app


@pytest.fixture
def config_path(tmp_path: Path) -> Path:
    path = tmp_path / "config.toml"
    path.write_text(f'[app]\nprovider = "Gemini"\n[model]\ndefault = "m"\n[paths]\nrequests_log = "{(tmp_path / "r.jsonl").as_posix()}"\n', encoding="utf-8")
    return path


async def test_a_new_key_is_used_without_a_restart(config_path: Path) -> None:
    provider = GeminiProvider(load_config(config_path))
    assert provider._get_client().key == "old"  # noqa: SLF001
    await _save(config_path, provider, "new")
    assert provider._get_client().key == "new"  # noqa: SLF001


async def test_a_new_key_is_used_even_if_the_config_could_not_be_written(config_path: Path) -> None:
    provider = GeminiProvider(load_config(config_path))
    provider._get_client()  # noqa: SLF001
    app = ChatApp(provider=provider, config=load_config(config_path), config_path=config_path)
    with patch("ui.chat.requests_today", return_value=0), patch("ui.settings.save_config", side_effect=PermissionError(13, "in use")):
        async with app.run_test(size=(120, 40)) as pilot:
            await pilot.press("f1")
            await pilot.pause()
            app.screen.query_one("#api-key-input", Input).value = "new"
            await pilot.press("ctrl+s")
            await pilot.pause()
            await pilot.press("escape")
            await pilot.pause()
    assert provider._get_client().key == "new"  # noqa: SLF001


def test_the_client_stays_while_its_key_does(store: dict[str, str], monkeypatch: pytest.MonkeyPatch) -> None:
    provider = GeminiProvider(AppConfig())
    client = provider._get_client()  # noqa: SLF001
    provider.update_config(AppConfig())
    assert provider._get_client() is client  # noqa: SLF001
    store.clear()  # or the store cannot be read now
    provider.update_config(AppConfig())
    assert provider._get_client() is client  # noqa: SLF001
    given = SimpleNamespace(key="given")
    provider = GeminiProvider(AppConfig(), client=given)
    provider.update_config(AppConfig())
    assert provider._get_client() is given  # noqa: SLF001


async def test_the_environment_variable_is_named_because_it_wins(config_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv(gemini.ENV_API_KEY, "from-outside")
    seen: list[str] = []
    provider = GeminiProvider(load_config(config_path))
    await _save(config_path, provider, "new", seen=seen)
    assert gemini.ENV_API_KEY in seen[0] and any(gemini.ENV_API_KEY in note for note in seen[2:])
    assert "from-outside" not in "".join(seen)
    assert provider._get_client().key == "from-outside"  # noqa: SLF001


async def test_without_the_variable_the_store_counts(config_path: Path, store: dict[str, str]) -> None:
    seen: list[str] = []
    await _save(config_path, FakeProvider(chunk_delay_seconds=0), seen=seen)
    assert seen[0] == "Key is currently: stored"
    store.clear()
    seen.clear()
    await _save(config_path, FakeProvider(chunk_delay_seconds=0), seen=seen)
    assert seen[0] == "Key is currently: not stored"


async def test_a_provider_in_capitals_stays_what_it_is(config_path: Path) -> None:
    before, seen = config_path.read_bytes(), []
    await _save(config_path, FakeProvider(chunk_delay_seconds=0), seen=seen)
    assert seen[1] == "gemini"
    assert config_path.read_bytes() == before
    assert not any("restart" in note for note in seen[2:])
