"""Entry point for neuro-chat (`python -m app`)."""

from __future__ import annotations

import sys

from core.backups import REPO_ROOT
from core.config import DEFAULT_CONFIG_PATH, AppConfig, load_config, not_toml
from core.history import ChatHistory
from core.memory import DamagedMemory, MemoryStore
from core.restore import RestoreError, finish_interrupted
from core.service_link import attach_terminal
from core.settings_schema import problems_in
from providers.base import LLMProvider
from providers.fake import FakeProvider
from ui.chat import ChatApp


def build_provider(config: AppConfig) -> LLMProvider:
    """Create the configured LLM provider from ``[app] provider``.

    Defaults to ``"fake"`` until real API usage is verified by the user.
    """
    provider_name = config.app.provider.strip().lower()
    if provider_name == "fake":
        return FakeProvider(chunk_delay_seconds=config.fake_provider.chunk_delay_seconds)
    if provider_name == "gemini":
        from providers.gemini import GeminiProvider

        return GeminiProvider(config=config)
    raise ValueError(
        f"Unknown provider {config.app.provider!r} in config.toml. "
        "Supported values: 'fake', 'gemini'."
    )


def main() -> None:
    try:
        config = load_config()
    except ValueError as exc:
        sys.exit(not_toml(DEFAULT_CONFIG_PATH, exc))
    for problem in problems_in(DEFAULT_CONFIG_PATH):
        print(problem, file=sys.stderr)
    try:
        finish_interrupted(REPO_ROOT)  # before anything reads or writes the memory, as the service does
    except RestoreError as exc:
        sys.exit(f"Not started. {exc}")
    provider = build_provider(config)
    # Always construct the store (cheap when disabled) so [memory] enabled can be
    # toggled live from the settings modal. ChatApp loads its embedding model, and only if
    # there is no service to attach to: the service has a model of its own.
    try:
        memory = MemoryStore(config)
    except DamagedMemory as exc:
        sys.exit(f"Not started. {exc}")
    try:
        app = ChatApp(
            provider=provider,
            system_prompt=config.personality.system_prompt,
            app_title=config.app.name,
            model_label=config.model.default or provider.name,
            memory=memory,
            config=config,
            config_path=DEFAULT_CONFIG_PATH,
            history=ChatHistory(),
            service_connector=lambda: attach_terminal(config),
        )
        app.run()
    finally:
        memory.close()


if __name__ == "__main__":
    main()
