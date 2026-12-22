"""``[discord]`` settings from config.toml, and the bot token (never stored in config.toml)."""

from __future__ import annotations

from dataclasses import dataclass, field
import os
from pathlib import Path
import tomllib

from core.config import (
    DEFAULT_CONFIG_PATH,
    DEFAULT_OWNER_NAME,
    DEFAULT_SCREEN_TRIGGER_PHRASES,
    load_config,
)

TOKEN_ENV = "DISCORD_TOKEN"
KEYRING_SERVICE, KEYRING_USER = "discord", "token"
COMPANION_CHAT = "Companion"  # where turns without a chat id go


class BotConfigError(RuntimeError):
    """The bot cannot start with the current settings; the message says what to fix."""


@dataclass(slots=True)
class DiscordConfig:
    enabled: bool = True
    guild_id: int = 0
    chat_channel_id: int = 0  # the main channel: terminal mirror, and everything no other channel claims
    active_chat_id: str = COMPANION_CHAT  # chat of chat_channel_id while ``channels`` is empty
    mirror_terminal: bool = True  # post terminal-typed messages and their replies to Discord
    owner_name: str = DEFAULT_OWNER_NAME  # who terminal-typed messages are attributed to
    voice_enabled: bool = True  # false: /join is refused
    owner_user_id: int = 0  # 0 = everyone on Discord is a guest, and nobody can trigger a screenshot
    channels: dict[str, str] = field(default_factory=dict)  # channel id -> chat id or title
    screen_trigger_phrases: list[str] = field(default_factory=lambda: list(DEFAULT_SCREEN_TRIGGER_PHRASES))

    def __post_init__(self) -> None:
        if not self.channels and self.chat_channel_id > 0:  # a config from before ``channels``
            self.channels = {str(self.chat_channel_id): self.active_chat_id}

    def chat_for(self, channel_id: int | None) -> str | None:
        """The chat a channel talks to, or None if the bot does not listen there."""
        return self.channels.get(str(channel_id))

    def channel_for(self, chat_id: str | None) -> int:
        """The channel a chat is shown in; the main channel wins a tie and takes everything unmapped."""
        wanted = chat_id or COMPANION_CHAT
        if self.chat_for(self.chat_channel_id) == wanted:
            return self.chat_channel_id
        return next((int(key) for key, chat in self.channels.items() if chat == wanted), self.chat_channel_id)

    def triggers_screenshot(self, text: str) -> bool:
        text = text.replace("\u2019", "'").casefold()  # phones type a curly apostrophe
        return any(phrase.casefold() in text for phrase in self.screen_trigger_phrases)

    def validate(self) -> None:
        missing = [name for name in ("guild_id", "chat_channel_id") if getattr(self, name) <= 0]
        if missing:
            raise BotConfigError(f"set {' and '.join(missing)} under [discord] in config.toml")
        if not all(key.isdecimal() and chat for key, chat in self.channels.items()):
            raise BotConfigError('[discord] channels must map channel ids to chat names, like { "123" = "Friends" }')


def load_discord_config(path: Path | str = DEFAULT_CONFIG_PATH) -> DiscordConfig:
    config_path = Path(path)
    if not config_path.exists():
        return DiscordConfig()
    with config_path.open("rb") as f:
        raw = tomllib.load(f).get("discord", {})
    shared = load_config(config_path).discord
    return DiscordConfig(
        enabled=bool(raw.get("enabled", True)),
        guild_id=int(raw.get("guild_id", 0)),
        chat_channel_id=int(raw.get("chat_channel_id", 0)),
        active_chat_id=str(raw.get("active_chat_id", "")).strip() or COMPANION_CHAT,
        mirror_terminal=bool(raw.get("mirror_terminal", True)),
        owner_name=shared.owner_name,
        voice_enabled=shared.voice_enabled,
        owner_user_id=shared.owner_user_id,
        channels=shared.channels,
        screen_trigger_phrases=shared.screen_trigger_phrases,
    )


def resolve_token() -> str:
    """``DISCORD_TOKEN``, else the OS credential store. The value never appears in an error."""
    token = os.environ.get(TOKEN_ENV, "").strip()
    if not token:
        try:
            import keyring

            token = (keyring.get_password(KEYRING_SERVICE, KEYRING_USER) or "").strip()
        except Exception:  # noqa: BLE001 - no keyring package or no usable backend
            token = ""
    if not token:
        raise BotConfigError(
            f"no Discord bot token. Set {TOKEN_ENV}, or store it with: "
            "python -c \"import keyring; keyring.set_password('discord','token','PASTE')\""
        )
    return token
