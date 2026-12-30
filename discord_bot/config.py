"""``[discord]`` settings from config.toml, and the bot token (never stored in config.toml)."""

from __future__ import annotations

from dataclasses import dataclass, field
import os
from pathlib import Path

from core.config import (
    DEFAULT_CHAT,
    DEFAULT_CONFIG_PATH,
    DEFAULT_OWNER_NAME,
    DEFAULT_SCREEN_TRIGGER_PHRASES,
    WatchSection,
    _read_toml,
    load_config,
)
from core.keys import stored_secret
from core.settings_schema import usable
from discord_bot.screen_request import asks_for_screen

TOKEN_ENV = "DISCORD_TOKEN"
KEYRING_SERVICE, KEYRING_USER = "discord", "token"
LISTEN_MODES = ("owner", "off")
WHISPER_MODELS = ("base.en", "tiny.en")


class BotConfigError(RuntimeError):
    """The bot cannot start with the current settings; the message says what to fix."""


@dataclass(slots=True)
class DiscordConfig:
    enabled: bool = True
    guild_id: int = 0
    chat_channel_id: int = 0  # the main channel: terminal mirror, and everything no other channel claims
    active_chat_id: str = DEFAULT_CHAT  # turns without a chat go here; also chat_channel_id's while ``channels`` is empty
    mirror_terminal: bool = True  # post terminal-typed messages and their replies to Discord
    owner_name: str = DEFAULT_OWNER_NAME  # who terminal-typed messages are attributed to
    voice_enabled: bool = True  # false: /join is refused
    auto_voice: bool = True  # follow the owner in and out of voice; needs voice_enabled and owner_user_id
    owner_user_id: int = 0  # 0 = everyone on Discord is a guest, and nobody can trigger a screenshot
    channels: dict[str, str] = field(default_factory=dict)  # channel id -> chat id or title
    screen_trigger_phrases: list[str] = field(default_factory=lambda: list(DEFAULT_SCREEN_TRIGGER_PHRASES))
    voice_listen: str = "owner"  # one of LISTEN_MODES; see ``listen_mode`` for what it comes down to
    voice_wake_word: str = ""  # if set, speech must contain this
    barge_in: bool = True  # talking stops Neuro
    voice_chat_id: str = ""  # "" = active_chat_id
    log_voice_transcripts: bool = True
    whisper_model: str = "base.en"  # one of WHISPER_MODELS
    record_commands: bool = True  # see discord_bot/command_log.py
    record_commands_in_roleplay: bool = False
    watch: WatchSection = field(default_factory=WatchSection)  # the [watch] section

    def __post_init__(self) -> None:
        self.voice_chat_id = self.voice_chat_id or self.active_chat_id
        if not self.channels and self.chat_channel_id > 0:  # a config from before ``channels``
            self.channels = {str(self.chat_channel_id): self.active_chat_id}

    def chat_for(self, channel_id: int | None) -> str | None:
        """The chat a channel talks to, or None if the bot does not listen there."""
        return self.channels.get(str(channel_id))

    def channel_for(self, chat_id: str | None) -> int:
        """The channel a chat is shown in; the main channel wins a tie and takes everything unmapped."""
        wanted = chat_id or self.active_chat_id
        if self.chat_for(self.chat_channel_id) == wanted:
            return self.chat_channel_id
        return next((int(key) for key, chat in self.channels.items() if chat == wanted), self.chat_channel_id)

    @property
    def listen_off_reason(self) -> str | None:
        """Why the bot listens to nobody in a call, or None if it listens to someone."""
        if self.voice_listen == "owner":
            return None if self.owner_user_id else 'voice_listen = "owner" needs owner_user_id'
        return 'voice_listen = "off"'

    @property
    def listen_mode(self) -> str:
        return "off" if self.listen_off_reason else self.voice_listen

    def hears(self, user_id: int) -> bool:
        """Whether this person's audio is looked at at all."""
        return self.listen_mode == "owner" and user_id == self.owner_user_id

    def accepts_speech(self, user_id: int, text: str) -> bool:
        """Whether something said in the call is meant for Neuro."""
        return self.hears(user_id) and self.voice_wake_word.casefold() in text.casefold()

    def triggers_screenshot(self, text: str) -> bool:
        """Whether this asks Neuro to look at the screen, or contains a phrase of the user's own. No phrases = never."""
        if not self.screen_trigger_phrases:
            return False
        if asks_for_screen(text):
            return True
        text = text.replace("\u2019", "'").casefold()  # phones type a curly apostrophe
        # One that is understood anyway is not looked for: "don't look at my screen" contains it too.
        return any(phrase.casefold() in text for phrase in self.screen_trigger_phrases if not asks_for_screen(phrase))

    def validate(self) -> None:
        missing = [name for name in ("guild_id", "chat_channel_id") if getattr(self, name) <= 0]
        if missing:
            raise BotConfigError(f"set {' and '.join(missing)} under [discord] in config.toml")
        if not all(key.isdecimal() and chat for key, chat in self.channels.items()):
            raise BotConfigError('[discord] channels must map channel ids to chat names, like { "123" = "Friends" }')
        if self.voice_listen not in LISTEN_MODES:
            raise BotConfigError(f"[discord] voice_listen must be one of: {', '.join(LISTEN_MODES)}")
        if self.whisper_model not in WHISPER_MODELS:
            raise BotConfigError(f"[discord] whisper_model must be one of: {', '.join(WHISPER_MODELS)}")


def load_discord_config(path: Path | str = DEFAULT_CONFIG_PATH) -> DiscordConfig:
    config_path = Path(path)
    if not config_path.exists():
        return DiscordConfig()
    raw = usable(_read_toml(config_path))[0].get("discord", {})
    app_config = load_config(config_path)
    shared = app_config.discord
    return DiscordConfig(
        enabled=bool(raw.get("enabled", True)),
        guild_id=int(raw.get("guild_id", 0)),
        chat_channel_id=int(raw.get("chat_channel_id", 0)),
        active_chat_id=shared.active_chat_id,
        mirror_terminal=bool(raw.get("mirror_terminal", True)),
        owner_name=shared.owner_name,
        voice_enabled=shared.voice_enabled,
        auto_voice=shared.auto_voice,
        owner_user_id=shared.owner_user_id,
        channels=shared.channels,
        screen_trigger_phrases=shared.screen_trigger_phrases,
        voice_listen=shared.voice_listen,
        voice_wake_word=shared.voice_wake_word,
        barge_in=shared.barge_in,
        voice_chat_id=shared.voice_chat_id,
        log_voice_transcripts=shared.log_voice_transcripts,
        whisper_model=shared.whisper_model,
        record_commands=shared.record_commands,
        record_commands_in_roleplay=shared.record_commands_in_roleplay,
        watch=app_config.watch,
    )


def resolve_token() -> str:
    """``DISCORD_TOKEN``, else the OS credential store. The value never appears in an error."""
    token = os.environ.get(TOKEN_ENV, "").strip() or stored_secret(KEYRING_SERVICE, KEYRING_USER)
    if not token:
        raise BotConfigError(
            f"no Discord bot token. Set {TOKEN_ENV}, or store it with: "
            "python -c \"import keyring; keyring.set_password('discord','token','PASTE')\""
        )
    return token
