"""TOML configuration loader and writer for neuro-chat.

API keys are NEVER stored in config.toml. Model names live in config.toml
rather than being hardcoded in application logic.
"""

from __future__ import annotations

from dataclasses import dataclass, field
import os
from pathlib import Path
import re
import tomllib
from typing import Any

from core.toml_edit import updated_text

DEFAULT_CONFIG_PATH = Path("config.toml")
DEFAULT_OWNER_NAME = "ricky"
DEFAULT_CHAT = "Companion"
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
class SummariesSection:
    """``[memory.summaries]``: a summary per person, the owner's included. Edited by hand only, so ``to_dict`` leaves it out."""

    enabled: bool = True
    guest_summary_every_turns: int = 30


@dataclass(slots=True)
class MemorySection:
    enabled: bool = True
    recent_buffer_size: int = 20
    summarize_every_n_turns: int = 15
    retrieval_top_k: int = 8
    embedding_model: str = "all-MiniLM-L6-v2"
    # Edited by hand only, so ``to_dict`` leaves it out.
    model_cache_dir: str = ""  # where fastembed keeps the model; "" = $FASTEMBED_CACHE_PATH, else the temp folder
    summaries: SummariesSection = field(default_factory=SummariesSection)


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
    max_reply_chars: int = 1800  # Discord takes 2000. What is said aloud has a lower limit (``core.brain.SPOKEN_MAX_CHARS``)
    max_output_tokens: int = 1024  # JSON reply budget (thinking tokens share it)
    orphan_timeout_s: float = 30.0  # shutdown_on_last_client: exit this long after the last one left


@dataclass(slots=True)
class RoleplaySection:
    """Roleplay chats (Discord ``/rp``). Edited by hand only, so ``to_dict`` leaves it out."""

    reply_max_chars: int = 600  # instead of [companion] max_reply_chars
    cast_enabled: bool = True  # "Cast: Name | voice_id" lines in a scenario give characters their own voice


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

    Only ``voice_enabled`` is written back by ``to_dict``: the others are edited by hand, and a save
    from a running terminal must not undo an edit made since it started (``save_config`` keeps them).
    """

    voice_enabled: bool = True  # false: /join is refused
    auto_voice: bool = True  # the bot joins, changes and leaves voice channels with the owner
    active_chat_id: str = DEFAULT_CHAT  # chat title (or id) for turns that name no chat, e.g. proactive ones
    owner_name: str = DEFAULT_OWNER_NAME  # who terminal-typed messages come from
    owner_user_id: int = 0  # the owner's Discord user id; 0 = nobody on Discord counts as the owner
    channels: dict[str, str] = field(default_factory=dict)  # Discord channel id -> chat id or title
    screen_trigger_phrases: list[str] = field(default_factory=lambda: list(DEFAULT_SCREEN_TRIGGER_PHRASES))
    voice_listen: str = "owner"  # whom the bot listens to in a call: owner | off
    voice_wake_word: str = ""  # if set, speech must contain this
    barge_in: bool = True  # the owner can interrupt Neuro in a call by talking
    voice_chat_id: str = ""  # chat for speech from a call; "" = active_chat_id
    log_voice_transcripts: bool = True  # post what was said in the call to the text channel
    whisper_model: str = "base.en"  # or "tiny.en", which needs less RAM and mishears more
    record_commands: bool = True  # write slash commands and their answers into the channel's chat
    record_commands_in_roleplay: bool = False  # also those used in a roleplay


@dataclass(slots=True)
class WatchSection:
    """Discord ``/watch``: periodic screenshots. Edited by hand only, so ``to_dict`` leaves it out."""

    interval_s: float = 600.0
    max_per_hour: int = 6


@dataclass(slots=True)
class TTSSection:
    model: str = "s3-pro-free"
    voice_id: str = ""  # Fish Audio reference_id; empty = default voice
    format: str = "mp3"
    timeout_s: float = 20.0


@dataclass(slots=True)
class QuotaSection:
    daily_limit: int = 500  # of each model
    reserve_for_user: int = 100
    switch_model_at: int = 450  # requests of [model] default in a day, then the fallback answers; 0 = never


@dataclass(slots=True)
class IdleSection:
    sleepy_after_s: float = 300.0  # measured from the user's last message, on any client
    asleep_after_s: float = 600.0  # no proactive turns from here until the next message
    proactive_min_s: float = 180.0
    proactive_max_s: float = 420.0
    proactive_max_per_hour: int = 0  # 0 = she only answers, and never writes again by herself
    screen_checkin: bool = False  # also ask what the user is working on (text only, no screenshot)
    scheduler_interval_s: float = 30.0  # how often the service considers a proactive turn
    quiet_after_s: float = 45.0  # no proactive turn within this long after a chat


@dataclass(slots=True)
class BackupSection:
    """Copies of memory and history (``core/backups.py``). Edited by hand only, so ``to_dict`` leaves it out."""

    enabled: bool = True
    every_hours: float = 1.0  # how old the last backup must be before the next
    keep: int = 14  # days (UTC): all backups of today, and the last one of each day before
    path: str = "backups"  # relative to the repo root
    include_config: bool = False  # config.toml holds Discord ids


@dataclass(slots=True)
class RemindersSection:
    """Discord ``/remind``. Edited by hand only, so ``to_dict`` leaves it out."""

    max_per_user: int = 50
    dm_option: bool = True  # /remind offers ``private``: the reminder comes as a direct message


@dataclass(slots=True)
class DiarySection:
    """Discord ``/diary``. Edited by hand only, so ``to_dict`` leaves it out."""

    enabled: bool = True


@dataclass(slots=True)
class SearchSection:
    """Discord ``/search``. Edited by hand only, so ``to_dict`` leaves it out."""

    owner_only: bool = True


@dataclass(slots=True)
class DocRagSection:
    """Discord ``/doc``. Edited by hand only, so ``to_dict`` leaves it out."""

    max_file_mb: float = 5.0


@dataclass(slots=True)
class BrainUISection:
    """The memory dashboard at ``/brain``. Edited by hand only, so ``to_dict`` leaves it out."""

    enabled: bool = True
    actions_enabled: bool = True  # pin, boost and forget a memory from the page; false = view only
    bloom_default: bool = False  # whether the glow is on when the page opens


@dataclass(slots=True)
class VoiceNotesSection:
    """Audio files in a Discord channel, transcribed locally. Edited by hand only, so ``to_dict`` leaves it out."""

    enabled: bool = True
    max_mb: float = 10.0


@dataclass(slots=True)
class RichPresenceSection:
    """"Training Neuro" on the user's own Discord profile. Edited by hand only, so ``to_dict`` leaves it out."""

    enabled: bool = True


@dataclass(slots=True)
class TTSSaySection:
    """Discord ``/say``. Edited by hand only, so ``to_dict`` leaves it out."""

    max_chars: int = 800


@dataclass(slots=True)
class BriefSection:
    """The daily brief. Edited by hand only, so ``to_dict`` leaves it out."""

    enabled: bool = False
    time_local: str = "09:00"  # HH:MM; sent once a day, at or after this time
    chat_id: str = ""  # chat id or title; "" = [discord] active_chat_id


@dataclass(slots=True)
class ToolsSection:
    """What the brain may do by itself during a turn (``core/tools.py``). Edited by hand only, so ``to_dict`` leaves it out."""

    enabled: bool = True
    max_rounds: int = 3  # model calls that may ask for tools, per turn; each one is a request


@dataclass(slots=True)
class ConsolidationSection:
    """The nightly tidying of the facts in memory. Edited by hand only, so ``to_dict`` leaves it out."""

    enabled: bool = True
    hour_local: int = 3  # once a day, after this hour
    min_new_facts: int = 10  # or as soon as there are this many new facts
    sort_new_facts: bool = True  # topics and links for a new fact within a minute, one small request each time


@dataclass(slots=True)
class ReflectionSection:
    """The nightly look back at the day's conversations. Edited by hand only, so ``to_dict`` leaves it out."""

    enabled: bool = True
    hour_local: int = 3  # once a day, after this hour
    min_exchanges: int = 10  # with fewer, it waits for another day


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
    roleplay: RoleplaySection = field(default_factory=RoleplaySection)
    service: ServiceSection = field(default_factory=ServiceSection)
    discord: DiscordSection = field(default_factory=DiscordSection)
    watch: WatchSection = field(default_factory=WatchSection)
    tts: TTSSection = field(default_factory=TTSSection)
    quota: QuotaSection = field(default_factory=QuotaSection)
    idle: IdleSection = field(default_factory=IdleSection)
    backup: BackupSection = field(default_factory=BackupSection)
    reminders: RemindersSection = field(default_factory=RemindersSection)
    diary: DiarySection = field(default_factory=DiarySection)
    search: SearchSection = field(default_factory=SearchSection)
    doc_rag: DocRagSection = field(default_factory=DocRagSection)
    brain_ui: BrainUISection = field(default_factory=BrainUISection)
    consolidation: ConsolidationSection = field(default_factory=ConsolidationSection)
    reflection: ReflectionSection = field(default_factory=ReflectionSection)
    voice_notes: VoiceNotesSection = field(default_factory=VoiceNotesSection)
    rich_presence: RichPresenceSection = field(default_factory=RichPresenceSection)
    tts_say: TTSSaySection = field(default_factory=TTSSaySection)
    brief: BriefSection = field(default_factory=BriefSection)
    tools: ToolsSection = field(default_factory=ToolsSection)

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
                "switch_model_at": self.quota.switch_model_at,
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
        }


def _read_toml(path: Path | str) -> dict[str, Any]:
    config_path = Path(path)
    if not config_path.exists():
        return {}
    return tomllib.loads(config_path.read_bytes().decode("utf-8-sig"))  # some editors put a byte order mark first


def load_config(path: Path | str = DEFAULT_CONFIG_PATH) -> AppConfig:
    """Load configuration from a TOML file, returning defaults if missing.

    A value that makes no sense counts as missing too (``core.settings_schema.usable``). ValueError if the file is not TOML at all.
    """
    raw = _read_toml(path)
    return _parse(raw) if raw else AppConfig()


def not_toml(path: Path | str, error: ValueError) -> str:
    """What to tell the user at the start if ``load_config`` raised ``error``. Its own text is left out: it can hold a Discord id."""
    place = re.search(r" \(at [^()]+\)$", str(error)) if isinstance(error, tomllib.TOMLDecodeError) else None
    return f"{Path(path).name} has a mistake in it{place[0] if place else ''}. Correct it, then start Neuro again."


def _listed(value: Any) -> Any:
    """One text without its brackets is a list of one, not of its letters: those would match every message."""
    return [value] if isinstance(value, str) else value


def _parse(raw: dict[str, Any]) -> AppConfig:
    from core.settings_schema import usable  # not above: it takes the fields and their types from here

    raw, _ = usable(raw)
    app_raw = raw.get("app", {})
    model_raw = raw.get("model", {})
    personality_raw = raw.get("personality", {})
    fake_raw = raw.get("fake_provider", {})
    memory_raw = raw.get("memory", {})
    ui_raw = raw.get("ui", {})
    paths_raw = raw.get("paths", {})
    companion_raw = raw.get("companion", {})
    roleplay_raw = raw.get("roleplay", {})
    service_raw = raw.get("service", {})
    discord_raw = raw.get("discord", {})
    watch_raw = raw.get("watch", {})
    tts_raw = raw.get("tts", {})
    quota_raw = raw.get("quota", {})
    idle_raw = raw.get("idle", {})
    backup_raw = raw.get("backup", {})
    summaries_raw = memory_raw.get("summaries", {})
    consolidation_raw = raw.get("consolidation", {})
    reflection_raw = raw.get("reflection", {})
    reminders_raw = raw.get("reminders", {})
    brain_ui_raw = raw.get("brain_ui", {})
    voice_notes_raw = raw.get("voice_notes", {})
    brief_raw = raw.get("brief", {})
    tools_raw = raw.get("tools", {})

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
            system_prompt=str(personality_raw.get("system_prompt", PersonalitySection().system_prompt)),
        ),
        fake_provider=FakeProviderSection(
            chunk_delay_seconds=float(fake_raw.get("chunk_delay_seconds", 0.08)),
        ),
        memory=MemorySection(
            enabled=bool(memory_raw.get("enabled", True)),
            recent_buffer_size=int(memory_raw.get("recent_buffer_size", 20)),
            summarize_every_n_turns=int(memory_raw.get("summarize_every_n_turns", 15)),
            retrieval_top_k=int(memory_raw.get("retrieval_top_k", 8)),
            embedding_model=str(memory_raw.get("embedding_model", "all-MiniLM-L6-v2")),
            model_cache_dir=str(memory_raw.get("model_cache_dir", "")).strip(),
            summaries=SummariesSection(
                enabled=bool(summaries_raw.get("enabled", True)),
                guest_summary_every_turns=int(summaries_raw.get("guest_summary_every_turns", 30)),
            ),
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
            max_reply_chars=int(companion_raw.get("max_reply_chars", 1800)),
            max_output_tokens=int(companion_raw.get("max_output_tokens", 1024)),
            orphan_timeout_s=float(companion_raw.get("orphan_timeout_s", 30)),
        ),
        roleplay=RoleplaySection(
            reply_max_chars=int(roleplay_raw.get("reply_max_chars", 600)),
            cast_enabled=bool(roleplay_raw.get("cast_enabled", True)),
        ),
        service=ServiceSection(
            host=str(service_raw.get("host", "127.0.0.1")),
            port=int(service_raw.get("port", 8765)),
            persistent=bool(service_raw.get("persistent", True)),
            shutdown_on_last_client=bool(service_raw.get("shutdown_on_last_client", False)),
        ),
        discord=DiscordSection(
            voice_enabled=bool(discord_raw.get("voice_enabled", True)),
            auto_voice=bool(discord_raw.get("auto_voice", True)),
            active_chat_id=str(discord_raw.get("active_chat_id", "")).strip() or DEFAULT_CHAT,
            owner_name=str(discord_raw.get("owner_name", "")).strip() or DEFAULT_OWNER_NAME,
            owner_user_id=int(discord_raw.get("owner_user_id", 0)),
            channels={str(k): str(v).strip() for k, v in discord_raw.get("channels", {}).items()},
            # A blank phrase would match every message.
            screen_trigger_phrases=[
                phrase
                for raw_phrase in _listed(discord_raw.get("screen_trigger_phrases", DEFAULT_SCREEN_TRIGGER_PHRASES))
                if (phrase := str(raw_phrase).strip())
            ],
            voice_listen=str(discord_raw.get("voice_listen", "owner")).strip().lower(),
            voice_wake_word=str(discord_raw.get("voice_wake_word", "")).strip(),
            barge_in=bool(discord_raw.get("barge_in", True)),
            voice_chat_id=str(discord_raw.get("voice_chat_id", "")).strip(),
            log_voice_transcripts=bool(discord_raw.get("log_voice_transcripts", True)),
            whisper_model=str(discord_raw.get("whisper_model", "base.en")).strip().lower(),
            record_commands=bool(discord_raw.get("record_commands", True)),
            record_commands_in_roleplay=bool(discord_raw.get("record_commands_in_roleplay", False)),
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
            switch_model_at=int(quota_raw.get("switch_model_at", 450)),
        ),
        idle=IdleSection(
            sleepy_after_s=float(idle_raw.get("sleepy_after_s", 300)),
            asleep_after_s=float(idle_raw.get("asleep_after_s", 600)),
            proactive_min_s=float(idle_raw.get("proactive_min_s", 180)),
            proactive_max_s=float(idle_raw.get("proactive_max_s", 420)),
            proactive_max_per_hour=int(idle_raw.get("proactive_max_per_hour", 0)),
            screen_checkin=bool(idle_raw.get("screen_checkin", False)),
            scheduler_interval_s=float(idle_raw.get("scheduler_interval_s", 30)),
            quiet_after_s=float(idle_raw.get("quiet_after_s", 45)),
        ),
        backup=BackupSection(
            enabled=bool(backup_raw.get("enabled", True)),
            every_hours=float(backup_raw.get("every_hours", 1)),
            keep=int(backup_raw.get("keep", 14)),
            path=str(backup_raw.get("path", "")).strip() or "backups",
            include_config=bool(backup_raw.get("include_config", False)),
        ),
        reminders=RemindersSection(
            max_per_user=int(reminders_raw.get("max_per_user", 50)),
            dm_option=bool(reminders_raw.get("dm_option", True)),
        ),
        diary=DiarySection(enabled=bool(raw.get("diary", {}).get("enabled", True))),
        search=SearchSection(owner_only=bool(raw.get("search", {}).get("owner_only", True))),
        doc_rag=DocRagSection(max_file_mb=float(raw.get("doc_rag", {}).get("max_file_mb", 5))),
        brain_ui=BrainUISection(
            enabled=bool(brain_ui_raw.get("enabled", True)),
            actions_enabled=bool(brain_ui_raw.get("actions_enabled", True)),
            bloom_default=bool(brain_ui_raw.get("bloom_default", False)),
        ),
        voice_notes=VoiceNotesSection(
            enabled=bool(voice_notes_raw.get("enabled", True)),
            max_mb=float(voice_notes_raw.get("max_mb", 10)),
        ),
        rich_presence=RichPresenceSection(enabled=bool(raw.get("rich_presence", {}).get("enabled", True))),
        tts_say=TTSSaySection(max_chars=int(raw.get("tts_say", {}).get("max_chars", 800))),
        brief=BriefSection(
            enabled=bool(brief_raw.get("enabled", False)),
            time_local=str(brief_raw.get("time_local", "09:00")).strip(),
            chat_id=str(brief_raw.get("chat_id", "")).strip(),
        ),
        tools=ToolsSection(
            enabled=bool(tools_raw.get("enabled", True)),
            max_rounds=int(tools_raw.get("max_rounds", 3)),
        ),
        consolidation=ConsolidationSection(
            enabled=bool(consolidation_raw.get("enabled", True)),
            hour_local=int(consolidation_raw.get("hour_local", 3)),
            min_new_facts=int(consolidation_raw.get("min_new_facts", 10)),
            sort_new_facts=bool(consolidation_raw.get("sort_new_facts", True)),
        ),
        reflection=ReflectionSection(
            enabled=bool(reflection_raw.get("enabled", True)),
            hour_local=int(reflection_raw.get("hour_local", 3)),
            min_exchanges=int(reflection_raw.get("min_exchanges", 10)),
        ),
    )


def write_toml(path: Path, data: dict[str, Any]) -> None:
    """Make the file say ``data``, in one step, and keep its comments (``core/toml_edit.py``).

    The service may read it at any moment, and an empty one would be a config without the user's ids.
    """
    path.parent.mkdir(parents=True, exist_ok=True)
    try:
        old = path.read_bytes().decode("utf-8-sig")
    except (FileNotFoundError, UnicodeDecodeError):
        old = ""
    tmp = path.with_name(path.name + ".tmp")
    try:
        with tmp.open("wb") as f:
            f.write(updated_text(old, data).encode("utf-8"))
            f.flush()
            os.fsync(f.fileno())  # else a power cut could leave an empty file
        os.replace(tmp, path)
    finally:
        tmp.unlink(missing_ok=True)


def save_config(config: AppConfig, path: Path | str = DEFAULT_CONFIG_PATH, *, base: AppConfig | None = None) -> None:
    """Persist configuration to a TOML file.

    Reads any existing TOML file first and merges known sections so unknown
    sections and keys are preserved instead of overwritten.

    ``base`` is the config that ``config`` was edited from: then only what differs is written, and what the desktop app
    has saved meanwhile stays. If nothing differs, neither does the file.
    """
    config_path = Path(path)
    existing: dict[str, object] = _read_toml(config_path)

    updated = config.to_dict()
    if base is not None and existing:
        old = base.to_dict()
        updated = {
            section: changed for section, values in updated.items()
            if (changed := {key: value for key, value in values.items() if value != old[section][key]})
        }
        if not updated:
            return
    for section, values in updated.items():
        current_section = existing.get(section)
        if isinstance(current_section, dict):
            merged = dict(current_section)
            merged.update(values)
            existing[section] = merged
        else:
            existing[section] = dict(values)

    write_toml(config_path, existing)
