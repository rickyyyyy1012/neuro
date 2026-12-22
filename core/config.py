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
DEFAULT_OWNER_NAME = "ricky"
DEFAULT_SCREEN_TRIGGER_PHRASES = (
    "look at my screen", "what's on my screen", "see my screen", "check my screen", "show me my screen",
)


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
class CompanionSection:
    enabled: bool = True
    max_reply_chars: int = 300
    max_output_tokens: int = 1024  # JSON reply budget (thinking tokens share it)
    orphan_timeout_s: float = 30.0  # shutdown_on_last_client: exit this long after the last one left


@dataclass(slots=True)
class ServiceSection:
    """Always-on companion service (``python -m core.companion_service``)."""

    host: str = "127.0.0.1"  # loopback only
    port: int = 8765
    persistent: bool = True  # runs until Ctrl+C
    shutdown_on_last_client: bool = False


@dataclass(slots=True)
class DiscordSection:
    """Discord settings shared with the service. ``discord_bot.config`` adds the bot's own (guild, main channel).

    Only the ``voice_*`` keys are written back by ``to_dict``: the others are edited by hand, and a save
    from a running terminal must not undo an edit made since it started (``save_config`` keeps them).
    """

    voice_enabled: bool = True  # false: /join is refused
    voice_mute_orb: bool = True  # while the bot speaks in a call the orb stays silent; false = both speak
    owner_name: str = DEFAULT_OWNER_NAME  # who terminal-typed and spoken messages come from
    owner_user_id: int = 0  # the owner's Discord user id; 0 = nobody on Discord counts as the owner
    channels: dict[str, str] = field(default_factory=dict)  # Discord channel id -> chat id or title
    screen_trigger_phrases: list[str] = field(default_factory=lambda: list(DEFAULT_SCREEN_TRIGGER_PHRASES))
    voice_listen: str = "owner"  # whom the bot listens to in a call: owner | everyone | off
    voice_wake_word: str = ""  # speech must contain this; required for "everyone"
    voice_chat_id: str = ""  # chat for speech from a call; "" = active_chat_id
    log_voice_transcripts: bool = True  # post what was said in the call to the text channel


@dataclass(slots=True)
class WatchSection:
    """Discord ``/watch``: periodic screenshots. Edited by hand only, so ``to_dict`` leaves it out."""

    interval_s: float = 600.0
    max_per_hour: int = 6


@dataclass(slots=True)
class OrbSection:
    """Orb-only settings, written by the orb's settings panel (never by the TUI's own saves)."""

    theme: str = "midnight"  # midnight | mono | amber
    muted: bool = False


@dataclass(slots=True)
class TTSSection:
    model: str = "s3-pro-free"
    voice_id: str = ""  # Fish Audio reference_id; empty = default voice
    format: str = "mp3"
    timeout_s: float = 20.0


@dataclass(slots=True)
class QuotaSection:
    daily_limit: int = 500
    reserve_for_user: int = 100


@dataclass(slots=True)
class IdleSection:
    sleepy_after_s: float = 300.0
    asleep_after_s: float = 600.0
    proactive_min_s: float = 180.0
    proactive_max_s: float = 420.0
    proactive_max_per_hour: int = 2
    screen_checkin: bool = False
    scheduler_interval_s: float = 30.0  # how often the orb server considers a proactive turn
    quiet_after_s: float = 45.0  # no proactive turn within this long after an orb chat


@dataclass(slots=True)
class SfxSection:
    enabled: bool = True


@dataclass(slots=True)
class SttSection:
    """Local speech-to-text sidecar (stt/stt_service.py in its own Python 3.12 venv)."""

    enabled: bool = True
    python: str = "stt/.venv/Scripts/python.exe"  # relative paths resolve against the repo root
    model: str = "base.en"
    language: str = "en"
    pause_while_speaking: bool = True
    resume_delay_ms: int = 350
    silence_timeout_s: float = 0.6
    device_name: str = ""  # input device name substring; "" = the Windows default input
    silero_sensitivity: float = 0.4  # RealtimeSTT VAD, 0..1, higher = triggers more easily


@dataclass(slots=True)
class AppConfig:
    app: AppSection = field(default_factory=AppSection)
    model: ModelSection = field(default_factory=ModelSection)
    personality: PersonalitySection = field(default_factory=PersonalitySection)
    fake_provider: FakeProviderSection = field(default_factory=FakeProviderSection)
    memory: MemorySection = field(default_factory=MemorySection)
    ui: UISection = field(default_factory=UISection)
    paths: PathsSection = field(default_factory=PathsSection)
    companion: CompanionSection = field(default_factory=CompanionSection)
    service: ServiceSection = field(default_factory=ServiceSection)
    discord: DiscordSection = field(default_factory=DiscordSection)
    watch: WatchSection = field(default_factory=WatchSection)
    tts: TTSSection = field(default_factory=TTSSection)
    quota: QuotaSection = field(default_factory=QuotaSection)
    idle: IdleSection = field(default_factory=IdleSection)
    sfx: SfxSection = field(default_factory=SfxSection)
    orb: OrbSection = field(default_factory=OrbSection)
    stt: SttSection = field(default_factory=SttSection)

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
            "companion": {
                "enabled": self.companion.enabled,
                "max_reply_chars": self.companion.max_reply_chars,
                "max_output_tokens": self.companion.max_output_tokens,
                "orphan_timeout_s": self.companion.orphan_timeout_s,
            },
            "service": {
                "host": self.service.host,
                "port": self.service.port,
                "persistent": self.service.persistent,
                "shutdown_on_last_client": self.service.shutdown_on_last_client,
            },
            "discord": {
                "voice_enabled": self.discord.voice_enabled,
                "voice_mute_orb": self.discord.voice_mute_orb,
            },
            "tts": {
                "model": self.tts.model,
                "voice_id": self.tts.voice_id,
                "format": self.tts.format,
                "timeout_s": self.tts.timeout_s,
            },
            "quota": {
                "daily_limit": self.quota.daily_limit,
                "reserve_for_user": self.quota.reserve_for_user,
            },
            "idle": {
                "sleepy_after_s": self.idle.sleepy_after_s,
                "asleep_after_s": self.idle.asleep_after_s,
                "proactive_min_s": self.idle.proactive_min_s,
                "proactive_max_s": self.idle.proactive_max_s,
                "proactive_max_per_hour": self.idle.proactive_max_per_hour,
                "screen_checkin": self.idle.screen_checkin,
                "scheduler_interval_s": self.idle.scheduler_interval_s,
                "quiet_after_s": self.idle.quiet_after_s,
            },
            "sfx": {
                "enabled": self.sfx.enabled,
            },
            "orb": {
                "theme": self.orb.theme,
                "muted": self.orb.muted,
            },
            "stt": {
                "enabled": self.stt.enabled,
                "python": self.stt.python,
                "model": self.stt.model,
                "language": self.stt.language,
                "pause_while_speaking": self.stt.pause_while_speaking,
                "resume_delay_ms": self.stt.resume_delay_ms,
                "silence_timeout_s": self.stt.silence_timeout_s,
                "device_name": self.stt.device_name,
                "silero_sensitivity": self.stt.silero_sensitivity,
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
    companion_raw = raw.get("companion", {})
    service_raw = raw.get("service", {})
    discord_raw = raw.get("discord", {})
    watch_raw = raw.get("watch", {})
    tts_raw = raw.get("tts", {})
    quota_raw = raw.get("quota", {})
    idle_raw = raw.get("idle", {})
    sfx_raw = raw.get("sfx", {})
    orb_raw = raw.get("orb", {})
    stt_raw = raw.get("stt", {})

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
        companion=CompanionSection(
            enabled=bool(companion_raw.get("enabled", True)),
            max_reply_chars=int(companion_raw.get("max_reply_chars", 300)),
            max_output_tokens=int(companion_raw.get("max_output_tokens", 1024)),
            orphan_timeout_s=float(companion_raw.get("orphan_timeout_s", 30)),
        ),
        service=ServiceSection(
            host=str(service_raw.get("host", "127.0.0.1")),
            port=int(service_raw.get("port", 8765)),
            persistent=bool(service_raw.get("persistent", True)),
            shutdown_on_last_client=bool(service_raw.get("shutdown_on_last_client", False)),
        ),
        discord=DiscordSection(
            voice_enabled=bool(discord_raw.get("voice_enabled", True)),
            voice_mute_orb=bool(discord_raw.get("voice_mute_orb", True)),
            owner_name=str(discord_raw.get("owner_name", "")).strip() or DEFAULT_OWNER_NAME,
            owner_user_id=int(discord_raw.get("owner_user_id", 0)),
            channels={str(k): str(v).strip() for k, v in discord_raw.get("channels", {}).items()},
            # A blank phrase would match every message.
            screen_trigger_phrases=[
                phrase
                for raw_phrase in discord_raw.get("screen_trigger_phrases", DEFAULT_SCREEN_TRIGGER_PHRASES)
                if (phrase := str(raw_phrase).strip())
            ],
            voice_listen=str(discord_raw.get("voice_listen", "owner")).strip().lower(),
            voice_wake_word=str(discord_raw.get("voice_wake_word", "")).strip(),
            voice_chat_id=str(discord_raw.get("voice_chat_id", "")).strip(),
            log_voice_transcripts=bool(discord_raw.get("log_voice_transcripts", True)),
        ),
        watch=WatchSection(
            interval_s=float(watch_raw.get("interval_s", 600)),
            max_per_hour=int(watch_raw.get("max_per_hour", 6)),
        ),
        tts=TTSSection(
            model=str(tts_raw.get("model", "s3-pro-free")),
            voice_id=str(tts_raw.get("voice_id", "")),
            format=str(tts_raw.get("format", "mp3")),
            timeout_s=float(tts_raw.get("timeout_s", 20)),
        ),
        quota=QuotaSection(
            daily_limit=int(quota_raw.get("daily_limit", 500)),
            reserve_for_user=int(quota_raw.get("reserve_for_user", 100)),
        ),
        idle=IdleSection(
            sleepy_after_s=float(idle_raw.get("sleepy_after_s", 300)),
            asleep_after_s=float(idle_raw.get("asleep_after_s", 600)),
            proactive_min_s=float(idle_raw.get("proactive_min_s", 180)),
            proactive_max_s=float(idle_raw.get("proactive_max_s", 420)),
            proactive_max_per_hour=int(idle_raw.get("proactive_max_per_hour", 2)),
            screen_checkin=bool(idle_raw.get("screen_checkin", False)),
            scheduler_interval_s=float(idle_raw.get("scheduler_interval_s", 30)),
            quiet_after_s=float(idle_raw.get("quiet_after_s", 45)),
        ),
        sfx=SfxSection(
            enabled=bool(sfx_raw.get("enabled", True)),
        ),
        orb=OrbSection(
            theme=str(orb_raw.get("theme", "midnight")),
            muted=bool(orb_raw.get("muted", False)),
        ),
        stt=SttSection(
            enabled=bool(stt_raw.get("enabled", True)),
            python=str(stt_raw.get("python", "stt/.venv/Scripts/python.exe")),
            model=str(stt_raw.get("model", "base.en")),
            language=str(stt_raw.get("language", "en")),
            pause_while_speaking=bool(stt_raw.get("pause_while_speaking", True)),
            resume_delay_ms=int(stt_raw.get("resume_delay_ms", 350)),
            silence_timeout_s=float(stt_raw.get("silence_timeout_s", 0.6)),
            device_name=str(stt_raw.get("device_name", "")),
            silero_sensitivity=float(stt_raw.get("silero_sensitivity", 0.4)),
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


def save_section(section: str, values: dict[str, object], path: Path | str = DEFAULT_CONFIG_PATH) -> None:
    """Merge ``values`` into one TOML table and leave every other table untouched.

    The orb server uses this: it must never write back a whole (possibly stale)
    ``AppConfig`` while the terminal app holds its own copy.
    """
    config_path = Path(path)
    existing: dict[str, object] = {}
    if config_path.exists():
        with config_path.open("rb") as f:
            existing = tomllib.load(f)
    current = existing.get(section)
    merged = dict(current) if isinstance(current, dict) else {}
    merged.update(values)
    existing[section] = merged
    config_path.parent.mkdir(parents=True, exist_ok=True)
    tmp = config_path.with_name(config_path.name + ".tmp")
    with tmp.open("wb") as f:
        tomli_w.dump(existing, f)
    tmp.replace(config_path)
