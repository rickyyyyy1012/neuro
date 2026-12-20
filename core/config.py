"""TOML configuration loader and writer for neuro-chat.

API keys are NEVER stored in config.toml. Model names live in config.toml
rather than being hardcoded in application logic.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path
import tomllib

import tomli_w

DEFAULT_CONFIG_PATH = Path("config.toml")


@dataclass(slots=True)
class AppSection:
    name: str = "neuro-chat"
    provider: str = "fake"


@dataclass(slots=True)
class ModelSection:
    default: str = ""
    fallback: str = ""
    thinking_level: str = "MINIMAL"
    max_prompt_tokens: int = 15000


@dataclass(slots=True)
class PersonalitySection:
    system_prompt: str = (
        "You are neuro-chat, a concise, helpful personal AI assistant running in the user's terminal."
    )


@dataclass(slots=True)
class FakeProviderSection:
    chunk_delay_seconds: float = 0.08


@dataclass(slots=True)
class MemorySection:
    enabled: bool = True
    recent_buffer_size: int = 20
    summarize_every_n_turns: int = 15
    retrieval_top_k: int = 5
    embedding_model: str = "all-MiniLM-L6-v2"


@dataclass(slots=True)
class UISection:
    icon_set: str = "nerd"
    theme: str = "midnight"


@dataclass(slots=True)
class PathsSection:
    memory_dir: str = "memory"
    logs_dir: str = "logs"
    requests_log: str = "logs/requests.jsonl"


@dataclass(slots=True)
class AppConfig:
    app: AppSection = field(default_factory=AppSection)
    model: ModelSection = field(default_factory=ModelSection)
    personality: PersonalitySection = field(default_factory=PersonalitySection)
    fake_provider: FakeProviderSection = field(default_factory=FakeProviderSection)
    memory: MemorySection = field(default_factory=MemorySection)
    ui: UISection = field(default_factory=UISection)
    paths: PathsSection = field(default_factory=PathsSection)

    def to_dict(self) -> dict[str, dict[str, object]]:
        return {
            "app": {
                "name": self.app.name,
                "provider": self.app.provider,
            },
            "model": {
                "default": self.model.default,
                "fallback": self.model.fallback,
                "thinking_level": self.model.thinking_level,
                "max_prompt_tokens": self.model.max_prompt_tokens,
            },
            "personality": {
                "system_prompt": self.personality.system_prompt,
            },
            "fake_provider": {
                "chunk_delay_seconds": self.fake_provider.chunk_delay_seconds,
            },
            "memory": {
                "enabled": self.memory.enabled,
                "recent_buffer_size": self.memory.recent_buffer_size,
                "summarize_every_n_turns": self.memory.summarize_every_n_turns,
                "retrieval_top_k": self.memory.retrieval_top_k,
                "embedding_model": self.memory.embedding_model,
            },
            "ui": {
                "icon_set": self.ui.icon_set,
                "theme": self.ui.theme,
            },
            "paths": {
                "memory_dir": self.paths.memory_dir,
                "logs_dir": self.paths.logs_dir,
                "requests_log": self.paths.requests_log,
            },
        }


def load_config(path: Path | str = DEFAULT_CONFIG_PATH) -> AppConfig:
    """Load configuration from a TOML file, returning defaults if missing."""
    config_path = Path(path)
    if not config_path.exists():
        return AppConfig()

    with config_path.open("rb") as f:
        raw = tomllib.load(f)

    app_raw = raw.get("app", {})
    model_raw = raw.get("model", {})
    personality_raw = raw.get("personality", {})
    fake_raw = raw.get("fake_provider", {})
    memory_raw = raw.get("memory", {})
    ui_raw = raw.get("ui", {})
    paths_raw = raw.get("paths", {})

    return AppConfig(
        app=AppSection(
            name=str(app_raw.get("name", "neuro-chat")),
            provider=str(app_raw.get("provider", "fake")),
        ),
        model=ModelSection(
            default=str(model_raw.get("default", "")),
            fallback=str(model_raw.get("fallback", "")),
            thinking_level=str(model_raw.get("thinking_level", "MINIMAL")),
            max_prompt_tokens=int(model_raw.get("max_prompt_tokens", 15000)),
        ),
        personality=PersonalitySection(
            system_prompt=str(personality_raw.get("system_prompt", PersonalitySection.system_prompt)),
        ),
        fake_provider=FakeProviderSection(
            chunk_delay_seconds=float(fake_raw.get("chunk_delay_seconds", 0.08)),
        ),
        memory=MemorySection(
            enabled=bool(memory_raw.get("enabled", True)),
            recent_buffer_size=int(memory_raw.get("recent_buffer_size", 20)),
            summarize_every_n_turns=int(memory_raw.get("summarize_every_n_turns", 15)),
            retrieval_top_k=int(memory_raw.get("retrieval_top_k", 5)),
            embedding_model=str(memory_raw.get("embedding_model", "all-MiniLM-L6-v2")),
        ),
        ui=UISection(
            icon_set=str(ui_raw.get("icon_set", "nerd")),
            theme=str(ui_raw.get("theme", "midnight")),
        ),
        paths=PathsSection(
            memory_dir=str(paths_raw.get("memory_dir", "memory")),
            logs_dir=str(paths_raw.get("logs_dir", "logs")),
            requests_log=str(paths_raw.get("requests_log", "logs/requests.jsonl")),
        ),
    )


def save_config(config: AppConfig, path: Path | str = DEFAULT_CONFIG_PATH) -> None:
    """Persist configuration to a TOML file using tomli-w.

    Reads any existing TOML file first and merges known sections so unknown
    sections and keys are preserved instead of overwritten.
    """
    config_path = Path(path)
    existing: dict[str, object] = {}
    if config_path.exists():
        with config_path.open("rb") as f:
            existing = tomllib.load(f)

    updated = config.to_dict()
    for section, values in updated.items():
        current_section = existing.get(section)
        if isinstance(current_section, dict):
            merged = dict(current_section)
            merged.update(values)
            existing[section] = merged
        else:
            existing[section] = dict(values)

    config_path.parent.mkdir(parents=True, exist_ok=True)
    with config_path.open("wb") as f:
        tomli_w.dump(existing, f)
