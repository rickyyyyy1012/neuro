"""Offline tests for ui.settings modal, config preservation, keyring, and validation."""

from __future__ import annotations

from pathlib import Path
import tomllib
from unittest.mock import patch

import pytest
from textual.widgets import Button, Input, Select, Static

from core.config import AppConfig, load_config, save_config
from providers.fake import FakeProvider
from ui.chat import ChatApp
from ui.settings import (
    KEYRING_SERVICE,
    KEYRING_USERNAME,
    SettingsScreen,
    validate_settings,
)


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
        patch("ui.chat.today_ok_count", return_value=0),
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


async def test_settings_api_key_is_masked_and_blank_does_not_overwrite(tmp_path: Path) -> None:
    cfg_path = tmp_path / "config.toml"
    _write_seed_config(cfg_path)
    app = ChatApp(
        provider=FakeProvider(chunk_delay_seconds=0.0),
        config=load_config(cfg_path),
        config_path=cfg_path,
    )

    with (
        patch("ui.chat.today_ok_count", return_value=0),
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
        patch("ui.chat.today_ok_count", return_value=0),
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
        patch("ui.chat.today_ok_count", return_value=0),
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
        patch("ui.chat.today_ok_count", return_value=0),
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
