"""Offline tests for ui.settings modal, config preservation, keyring, and validation."""

from __future__ import annotations

from pathlib import Path
import tomllib
from unittest.mock import patch

import pytest
from textual.widgets import Button, Input, Select, Static

from core.config import AppConfig, load_config, save_config
from providers.fake import FakeProvider
from ui.chat import ChatApp, persist_ui_theme
from ui.settings import (
    KEYRING_SERVICE,
    KEYRING_USERNAME,
    SettingsScreen,
    validate_settings,
)


@pytest.fixture(autouse=True)
def _no_key_in_the_environment(monkeypatch: pytest.MonkeyPatch) -> None:
    """F1 names the variable if it is set, and it may be on the PC that runs this."""
    monkeypatch.delenv("GEMINI_API_KEY", raising=False)


def _write_seed_config(path: Path) -> None:
    path.write_text(
        """
[app]
name = "neuro-chat"
provider = "fake"

[model]
default = "gemini-3.5-flash-lite"
fallback = "gemini-3.1-flash-lite"
thinking_level = "MINIMAL"
max_prompt_tokens = 15000

[personality]
system_prompt = "Initial prompt."

[memory]
enabled = true
recent_buffer_size = 20
summarize_every_n_turns = 15
retrieval_top_k = 5
embedding_model = "all-MiniLM-L6-v2"

[custom]
keep_me = "preserved"
""".strip()
        + "\n",
        encoding="utf-8",
    )


async def test_settings_modal_save_updates_config_preserves_unknown_and_reopens(
    tmp_path: Path,
) -> None:
    cfg_path = tmp_path / "config.toml"
    _write_seed_config(cfg_path)
    cfg = load_config(cfg_path)
    app = ChatApp(provider=FakeProvider(chunk_delay_seconds=0.0), config=cfg, config_path=cfg_path)

    with (
        patch("ui.chat.requests_today", return_value=0),
        patch("keyring.get_password", return_value=None),
        patch("keyring.set_password") as mock_set,
    ):
        async with app.run_test(size=(100, 40)) as pilot:
            await pilot.press("f1")
            await pilot.pause()
            assert isinstance(app.screen, SettingsScreen)

            app.screen.query_one("#model-name-input", Input).value = "gemini-custom-test"
            app.screen.query_one("#provider-select", Select).value = "gemini"
            app.screen.query_one("#retrieval-top-k-input", Input).value = "7"

            await pilot.click("#save-button")
            await pilot.pause()
            assert not isinstance(app.screen, SettingsScreen)

            # Verify TOML persisted and unknown section preserved.
            raw_text = cfg_path.read_text(encoding="utf-8")
            parsed = tomllib.loads(raw_text)
            assert parsed["model"]["default"] == "gemini-custom-test"
            assert parsed["app"]["provider"] == "gemini"
            assert parsed["memory"]["retrieval_top_k"] == 7
            assert parsed["custom"]["keep_me"] == "preserved"
            assert "api_key" not in raw_text
            mock_set.assert_not_called()

            # Re-open and verify values were read back.
            await pilot.press("f1")
            await pilot.pause()
            assert isinstance(app.screen, SettingsScreen)
            assert app.screen.query_one("#model-name-input", Input).value == "gemini-custom-test"
            assert app.screen.query_one("#provider-select", Select).value == "gemini"
            assert app.screen.query_one("#retrieval-top-k-input", Input).value == "7"


async def test_fish_voice_id_from_settings_reaches_tts_body(tmp_path: Path, monkeypatch) -> None:
    """F1 -> 'Fish voice ID' -> save -> the next TTS call sends it as reference_id; blank omits it."""
    from core.tts import ENV_FISH_KEY, FishTTS
    from tests.test_tts import _Resp, _Session

    monkeypatch.setenv(ENV_FISH_KEY, "sk-test")
    cfg_path = tmp_path / "config.toml"
    _write_seed_config(cfg_path)
    app = ChatApp(provider=FakeProvider(chunk_delay_seconds=0.0), config=load_config(cfg_path), config_path=cfg_path)

    async def tts_body() -> dict:
        # The service builds FishTTS from config.toml when it starts; the model header stays fixed.
        session = _Session([_Resp(200, b"mp3")])
        tts = FishTTS(load_config(cfg_path), session=session, log_path=tmp_path / "tts.jsonl")
        assert await tts.synthesize("hi") == b"mp3"
        assert session.calls[0]["headers"]["model"] == "s3-pro-free"
        return session.calls[0]["json"]

    with patch("ui.chat.requests_today", return_value=0), patch("keyring.get_password", return_value=None):
        async with app.run_test(size=(100, 40)) as pilot:
            assert "reference_id" not in await tts_body()  # default config: blank voice

            for value, expected in (("  voice-abc123  ", "voice-abc123"), ("", None)):
                await pilot.press("f1")
                await pilot.pause()
                assert isinstance(app.screen, SettingsScreen)
                field = app.screen.query_one("#voice-id-input", Input)
                field.value = value
                await pilot.click("#save-button")
                await pilot.pause()
                assert not isinstance(app.screen, SettingsScreen)
                assert app.config.tts.voice_id == (expected or "")  # live config updated too
                assert tomllib.loads(cfg_path.read_text(encoding="utf-8"))["tts"]["voice_id"] == (expected or "")
                body = await tts_body()
                if expected:
                    assert body["reference_id"] == expected
                else:
                    assert "reference_id" not in body

            await pilot.press("f1")  # reopening shows the saved (blank) value
            await pilot.pause()
            assert app.screen.query_one("#voice-id-input", Input).value == ""


def test_fish_voice_id_read_per_call_not_cached() -> None:
    from core.config import AppConfig
    from core.tts import FishTTS

    cfg = AppConfig()
    tts = FishTTS(cfg)
    assert "reference_id" not in tts._body("x")  # noqa: SLF001
    cfg.tts.voice_id = "v1"
    assert tts._body("x")["reference_id"] == "v1"  # noqa: SLF001


def _edit(path: Path, *changes: tuple[str, str]) -> None:
    """What the desktop app saves while the terminal is open."""
    text = path.read_text(encoding="utf-8")
    for old, new in changes:
        assert old in text
        text = text.replace(old, new)
    path.write_text(text, encoding="utf-8")


async def test_f1_keeps_what_was_saved_elsewhere(tmp_path: Path) -> None:
    """The terminal has loaded config.toml when it started. The desktop app may have changed it since then."""
    cfg_path = tmp_path / "config.toml"
    _write_seed_config(cfg_path)
    app = ChatApp(provider=FakeProvider(chunk_delay_seconds=0.0), config=load_config(cfg_path), config_path=cfg_path)

    with patch("ui.chat.requests_today", return_value=0), patch("keyring.get_password", return_value=None):
        async with app.run_test(size=(100, 40)) as pilot:
            _edit(cfg_path, ("retrieval_top_k = 5", "retrieval_top_k = 9"), ("[custom]", "[quota]\nreserve_for_user = 50\n\n[custom]"))
            await pilot.press("f1")
            await pilot.pause()
            assert app.screen.query_one("#retrieval-top-k-input", Input).value == "9"  # what is in the file now
            _edit(cfg_path, ("summarize_every_n_turns = 15", "summarize_every_n_turns = 40"))  # and while F1 is open
            app.screen.query_one("#model-name-input", Input).value = "gemini-custom-test"
            await pilot.press("ctrl+s")
            await pilot.pause()
            assert not isinstance(app.screen, SettingsScreen)
            assert app.config.memory.retrieval_top_k == 9 and app.config.quota.reserve_for_user == 50

    saved = tomllib.loads(cfg_path.read_text(encoding="utf-8"))
    assert saved["model"]["default"] == "gemini-custom-test"
    assert saved["memory"]["retrieval_top_k"] == 9 and saved["memory"]["summarize_every_n_turns"] == 40
    assert saved["quota"] == {"reserve_for_user": 50} and saved["custom"] == {"keep_me": "preserved"}
    assert "idle" not in saved and "tts" not in saved  # nothing that was not there, and not changed


async def test_f1_without_a_change_leaves_the_file_as_it_is(tmp_path: Path) -> None:
    cfg_path = tmp_path / "config.toml"
    _write_seed_config(cfg_path)
    _edit(cfg_path, ("[custom]", "# my own comment\n[custom]"))
    before = cfg_path.read_bytes()
    app = ChatApp(provider=FakeProvider(chunk_delay_seconds=0.0), config=load_config(cfg_path), config_path=cfg_path)
    with patch("ui.chat.requests_today", return_value=0), patch("keyring.get_password", return_value=None):
        async with app.run_test(size=(100, 40)) as pilot:
            await pilot.press("f1")
            await pilot.pause()
            await pilot.press("ctrl+s")
            await pilot.pause()
            assert not isinstance(app.screen, SettingsScreen)
    assert cfg_path.read_bytes() == before


@pytest.mark.parametrize("broken", ["", "[model\n", None])
async def test_f1_opens_with_the_terminals_own_settings_if_the_file_cannot_be_used(tmp_path: Path, broken: str | None) -> None:
    cfg_path = tmp_path / "config.toml"
    _write_seed_config(cfg_path)
    app = ChatApp(provider=FakeProvider(chunk_delay_seconds=0.0), config=load_config(cfg_path), config_path=cfg_path)
    with patch("ui.chat.requests_today", return_value=0), patch("keyring.get_password", return_value=None):
        async with app.run_test(size=(100, 40)) as pilot:
            cfg_path.unlink()
            if broken is not None:
                cfg_path.write_text(broken, encoding="utf-8")
            await pilot.press("f1")
            await pilot.pause()
            assert app.screen.query_one("#model-name-input", Input).value == "gemini-3.5-flash-lite"
            if broken == "[model\n":  # nothing can be put into it, and that is said instead of ending the terminal
                await pilot.press("ctrl+s")
                await pilot.pause()
                assert "config.toml" in str(app.screen.query_one("#settings-error", Static).render())
                assert cfg_path.read_text(encoding="utf-8") == broken


async def test_f1_shows_the_default_for_a_senseless_value(tmp_path: Path) -> None:
    cfg_path = tmp_path / "config.toml"
    _write_seed_config(cfg_path)
    app = ChatApp(provider=FakeProvider(chunk_delay_seconds=0.0), config=load_config(cfg_path), config_path=cfg_path)
    with patch("ui.chat.requests_today", return_value=0), patch("keyring.get_password", return_value=None):
        async with app.run_test(size=(100, 40)) as pilot:
            cfg_path.write_text("[model]\ndefault = 'edited'\n[memory]\nretrieval_top_k = 'many'\n", encoding="utf-8")
            await pilot.press("f1")
            await pilot.pause()
            assert app.screen.query_one("#model-name-input", Input).value == "edited"
            assert app.screen.query_one("#retrieval-top-k-input", Input).value == "8"


def test_the_theme_key_replaces_the_file_in_one_step(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    cfg_path = tmp_path / "config.toml"
    _write_seed_config(cfg_path)
    before = cfg_path.read_bytes()

    def fail(*_: object) -> None:
        assert cfg_path.read_bytes() == before  # what the service would read now
        raise OSError("disk full")

    monkeypatch.setattr("core.config.os.fsync", fail)
    with pytest.raises(OSError):
        persist_ui_theme(cfg_path, "mono")
    assert cfg_path.read_bytes() == before and [file.name for file in tmp_path.iterdir()] == ["config.toml"]


async def test_settings_api_key_is_masked_and_blank_does_not_overwrite(tmp_path: Path) -> None:
    cfg_path = tmp_path / "config.toml"
    _write_seed_config(cfg_path)
    app = ChatApp(
        provider=FakeProvider(chunk_delay_seconds=0.0),
        config=load_config(cfg_path),
        config_path=cfg_path,
    )

    with (
        patch("ui.chat.requests_today", return_value=0),
        patch("keyring.get_password", return_value="secret-existing-key"),
        patch("keyring.set_password") as mock_set,
    ):
        async with app.run_test(size=(100, 40)) as pilot:
            await pilot.press("f1")
            await pilot.pause()
            assert isinstance(app.screen, SettingsScreen)

            key_input = app.screen.query_one("#api-key-input", Input)
            key_status = str(app.screen.query_one("#api-key-status", Static).render())

            assert key_input.password is True
            assert key_input.value == ""
            assert "stored" in key_status
            assert "not stored" not in key_status
            assert "secret-existing-key" not in key_status

            await pilot.click("#save-button")
            await pilot.pause()
            mock_set.assert_not_called()


async def test_settings_api_key_stores_new_value_in_keyring_only(tmp_path: Path) -> None:
    cfg_path = tmp_path / "config.toml"
    _write_seed_config(cfg_path)
    app = ChatApp(
        provider=FakeProvider(chunk_delay_seconds=0.0),
        config=load_config(cfg_path),
        config_path=cfg_path,
    )

    with (
        patch("ui.chat.requests_today", return_value=0),
        patch("keyring.get_password", return_value=None),
        patch("keyring.set_password") as mock_set,
    ):
        async with app.run_test(size=(100, 40)) as pilot:
            await pilot.press("f1")
            await pilot.pause()
            assert isinstance(app.screen, SettingsScreen)

            key_status = str(app.screen.query_one("#api-key-status", Static).render())
            assert "not stored" in key_status

            app.screen.query_one("#api-key-input", Input).value = "new-secret-key"
            await pilot.click("#save-button")
            await pilot.pause()

            mock_set.assert_called_once_with(KEYRING_SERVICE, KEYRING_USERNAME, "new-secret-key")
            assert "new-secret-key" not in cfg_path.read_text(encoding="utf-8")


async def test_settings_modal_stays_open_on_invalid_integer(tmp_path: Path) -> None:
    cfg_path = tmp_path / "config.toml"
    _write_seed_config(cfg_path)
    app = ChatApp(
        provider=FakeProvider(chunk_delay_seconds=0.0),
        config=load_config(cfg_path),
        config_path=cfg_path,
    )

    with (
        patch("ui.chat.requests_today", return_value=0),
        patch("keyring.get_password", return_value=None),
    ):
        async with app.run_test(size=(100, 40)) as pilot:
            await pilot.press("f1")
            await pilot.pause()
            assert isinstance(app.screen, SettingsScreen)

            app.screen.query_one("#max-prompt-tokens-input", Input).value = "not-a-number"
            await pilot.click("#save-button")
            await pilot.pause()

            # Modal must remain open with a visible error message.
            assert isinstance(app.screen, SettingsScreen)
            err = str(app.screen.query_one("#settings-error", Static).render())
            assert "max_prompt_tokens" in err


async def test_thinking_level_hot_reloads_into_gemini_provider(tmp_path: Path) -> None:
    from types import SimpleNamespace
    from unittest.mock import MagicMock

    from providers.gemini import GeminiProvider

    cfg_path = tmp_path / "config.toml"
    _write_seed_config(cfg_path)
    cfg = load_config(cfg_path)

    mock_client = MagicMock()
    mock_client.models.generate_content_stream.return_value = iter([SimpleNamespace(text="ok")])
    provider = GeminiProvider(config=cfg, client=mock_client, log_path=tmp_path / "req.jsonl")
    app = ChatApp(provider=provider, config=cfg, config_path=cfg_path)

    with (
        patch("ui.chat.requests_today", return_value=0),
        patch("keyring.get_password", return_value=None),
    ):
        async with app.run_test(size=(100, 40)) as pilot:
            await pilot.press("f1")
            await pilot.pause()
            app.screen.query_one("#thinking-level-select", Select).value = "HIGH"
            await pilot.click("#save-button")
            await pilot.pause()

            await pilot.click("#chat-input")
            await pilot.press(*"hello")
            await pilot.press("enter")
            await app.workers.wait_for_complete()
            await pilot.pause()

    kwargs = mock_client.models.generate_content_stream.call_args.kwargs
    assert kwargs["config"].thinking_config.thinking_level.name == "HIGH"


def test_validate_settings_rejects_invalid_thinking_level_and_ints() -> None:
    cfg = AppConfig()
    with pytest.raises(ValueError, match="thinking_level"):
        validate_settings(
            base_config=cfg,
            system_prompt="s",
            model_name="m",
            model_fallback="f",
            thinking_level="EXTREME_BOGUS",
            max_prompt_tokens="15000",
            provider="fake",
            memory_enabled=True,
            recent_buffer_size="20",
            summarize_every_n_turns="15",
            retrieval_top_k="5",
        )

    with pytest.raises(ValueError, match="retrieval_top_k"):
        validate_settings(
            base_config=cfg,
            system_prompt="s",
            model_name="m",
            model_fallback="f",
            thinking_level="MINIMAL",
            max_prompt_tokens="15000",
            provider="fake",
            memory_enabled=True,
            recent_buffer_size="20",
            summarize_every_n_turns="15",
            retrieval_top_k="0",
        )

    with pytest.raises(ValueError, match="provider"):
        validate_settings(
            base_config=cfg,
            system_prompt="s",
            model_name="m",
            model_fallback="f",
            thinking_level="MINIMAL",
            max_prompt_tokens="15000",
            provider="openai",
            memory_enabled=True,
            recent_buffer_size="20",
            summarize_every_n_turns="15",
            retrieval_top_k="5",
        )
