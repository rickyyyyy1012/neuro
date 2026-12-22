"""``[discord]`` settings from config.toml, and the bot token (never stored in config.toml)."""

from __future__ import annotations

from dataclasses import dataclass
import os
from pathlib import Path
import tomllib

from core.config import DEFAULT_CONFIG_PATH

TOKEN_ENV = "DISCORD_TOKEN"
KEYRING_SERVICE, KEYRING_USER = "discord", "token"
DEFAULT_OWNER_NAME = "ricky"


class BotConfigError(RuntimeError):
    """The bot cannot start with the current settings; the message says what to fix."""


@dataclass(slots=True)
class DiscordConfig:
    enabled: bool = True
    guild_id: int = 0
    chat_channel_id: int = 0
    active_chat_id: str = "Companion"  # chat id; anything else means the "Companion" chat
    mirror_terminal: bool = True  # post terminal-typed messages and their replies to Discord
    owner_name: str = DEFAULT_OWNER_NAME  # who terminal-typed messages are attributed to
    voice_enabled: bool = True  # false: /join is refused

    def validate(self) -> None:
        missing = [name for name in ("guild_id", "chat_channel_id") if getattr(self, name) <= 0]
        if missing:
            raise BotConfigError(f"set {' and '.join(missing)} under [discord] in config.toml")


def load_discord_config(path: Path | str = DEFAULT_CONFIG_PATH) -> DiscordConfig:
    config_path = Path(path)
    if not config_path.exists():
        return DiscordConfig()
    with config_path.open("rb") as f:
        raw = tomllib.load(f).get("discord", {})
    return DiscordConfig(
        enabled=bool(raw.get("enabled", True)),
        guild_id=int(raw.get("guild_id", 0)),
        chat_channel_id=int(raw.get("chat_channel_id", 0)),
        active_chat_id=str(raw.get("active_chat_id", "Companion")),
        mirror_terminal=bool(raw.get("mirror_terminal", True)),
        owner_name=str(raw.get("owner_name", "")).strip() or DEFAULT_OWNER_NAME,
        voice_enabled=bool(raw.get("voice_enabled", True)),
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
