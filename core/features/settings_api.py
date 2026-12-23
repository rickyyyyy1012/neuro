"""The settings of the desktop app: config.toml and the API keys.

- ``GET  /settings``  -> ``Settings`` in desktop/src/lib/types.ts: every field with its value in the file, and whether each key is stored.
- ``POST /settings`` ``{section: {field: value}}`` -> ``SettingsSaved``. All of it is saved, or nothing.
- ``POST /keys`` ``{"name", "value"}`` -> ``{"ok", "stored", "source"}``: a key for the credential store of the PC. It is never sent back,
  logged, or put into an error.

An error is ``{"error": "<code>", "message": "<text for the user>"}`` with a status that fits. What may be changed, and which
changes the running service uses at once, is in ``core/settings_schema.py``.
"""

from __future__ import annotations

import asyncio
from collections.abc import Iterable
from pathlib import Path
import os
import re
import sys
from typing import Any

from aiohttp import web

from core.features._registry import FeatureContext, Route
from core.keys import stored_secret
from core.settings_schema import (
    SETTINGS, ConfigFileError, InvalidSettings, apply_live, describe, read_file, validate, values, write_file,
)

HEADERS = {"Cache-Control": "no-store", "X-Content-Type-Options": "nosniff"}
# name -> environment variable, and service and name in the credential store (the table in AGENTS.md)
KEYS = {
    "gemini": ("GEMINI_API_KEY", "neuro-chat", "api_key"),
    "fish": ("FISH_API_KEY", "fish-audio", "api_key"),
    "discord": ("DISCORD_TOKEN", "discord", "token"),
    "langsearch": ("LANGSEARCH_API_KEY", "langsearch", "api_key"),
}
KEY_MAX_CHARS = 512  # the Windows credential store takes about 1200
_KEY = re.compile(r"[!-~]+")  # it goes into an HTTP header: ASCII without spaces


class RequestError(Exception):
    """An answer other than 200. The message is for the user."""

    def __init__(self, status: int, code: str, message: str) -> None:
        super().__init__(code)
        self.status, self.code, self.message = status, code, message


# ----------------------------------------------------------------------- keys


def key_state(name: str) -> dict[str, Any]:
    """``KeyState``. Can block, like every call of the credential store: not for the event loop."""
    variable, service, username = KEYS[name]
    if os.environ.get(variable, "").strip():
        return {"stored": True, "source": "environment"}  # it wins, so what is stored does not matter
    stored = bool(stored_secret(service, username))
    return {"stored": stored, "source": "keyring" if stored else None}


def key_states() -> dict[str, dict[str, Any]]:
    return {name: key_state(name) for name in KEYS}


def clean_key(raw: Any) -> str:
    """The key without the spaces around it. Raises RequestError, which never holds the key."""
    key = raw.strip() if isinstance(raw, str) else ""
    if not key:
        raise RequestError(400, "invalid_key", "Paste the key first.")
    if len(key) > KEY_MAX_CHARS:
        raise RequestError(400, "invalid_key", "That is too long for a key.")
    if not _KEY.fullmatch(key):
        raise RequestError(400, "invalid_key", "A key has no spaces, line breaks or special characters in it. Copy it again.")
    return key


def store_key(name: str, key: str) -> bool:
    """Whether it is in the credential store now. Can block."""
    _variable, service, username = KEYS[name]
    try:
        import keyring

        keyring.set_password(service, username, key)
    except Exception as exc:  # noqa: BLE001 - only its type: the text could hold the key
        print(f"settings: the {name} key was not stored ({type(exc).__name__})", file=sys.stderr)
        return False
    return stored_secret(service, username) == key  # a backend that does nothing raises nothing


# ---------------------------------------------------------------- the feature


async def read_json(request: web.Request) -> Any:
    """The body of a POST that changes something, as in ``BrainUI._read_action``.

    The service takes the token from the address too, which any other site could link or post a form to. Without it there, it was the
    header that the service has checked. Another site can send neither that nor JSON.
    """
    if "token" in request.query:
        raise RequestError(400, "token_in_address", "The token must be in the header.")
    if request.content_type != "application/json":
        raise RequestError(400, "json_required", "The request must be JSON.")
    try:
        return await request.json()
    except (ValueError, LookupError, RecursionError):  # LookupError: an unknown charset
        raise RequestError(400, "bad_body", "The request is not valid JSON.") from None


class SettingsAPI:
    def __init__(self, ctx: FeatureContext) -> None:
        self.ctx = ctx

    def routes(self) -> list[Route]:
        return [
            Route("GET", "/settings", self._get_settings),
            Route("POST", "/settings", self._post_settings),
            Route("POST", "/keys", self._post_key),
        ]

    # ------------------------------------------------------------- requests

    async def _get_settings(self, _request: web.Request) -> web.Response:
        try:
            raw, config = read_file(self.ctx.config_path) if self.ctx.config_path is not None else ({}, self.ctx.config)
        except ConfigFileError as exc:
            return _error(503, exc.code, exc.message)
        return web.json_response({
            "sections": describe(values(config, raw)),
            "keys": await asyncio.to_thread(key_states),
            "restart_required": [name for name, setting in SETTINGS.items() if setting.restarts],
            "hot_reloadable": [name for name, setting in SETTINGS.items() if setting.live],
            "writable": self.ctx.config_path is not None,
        }, headers=HEADERS)

    async def _post_settings(self, request: web.Request) -> web.Response:
        try:
            patch = await read_json(request)
            if self.ctx.config_path is None:
                raise RequestError(409, "not_writable", "The service was started without a config file, so nothing can be saved.")
            return web.json_response(self.save(patch, self.ctx.config_path), headers=HEADERS)
        except RequestError as exc:
            return _error(exc.status, exc.code, exc.message)
        except InvalidSettings as exc:
            return _error(400, "invalid_settings", str(exc))
        except ConfigFileError as exc:
            return _error(503, exc.code, exc.message)

    async def _post_key(self, request: web.Request) -> web.Response:
        try:
            body = await read_json(request)
            name = body.get("name") if isinstance(body, dict) else None
            if not isinstance(name, str) or name not in KEYS:
                raise RequestError(400, "unknown_key", f"The name must be one of {', '.join(KEYS)}.")
            key = clean_key(body.get("value"))
            if not await asyncio.to_thread(store_key, name, key):
                raise RequestError(503, "key_not_stored", "The key could not be saved in the credential store of this PC.")
            return web.json_response({"ok": True, **await asyncio.to_thread(key_state, name)}, headers=HEADERS)
        except RequestError as exc:
            return _error(exc.status, exc.code, exc.message)

    # ----------------------------------------------------------------- save

    def save(self, patch: Any, path: Path) -> dict[str, Any]:
        """Check, write, and use at once what the service can. Raises InvalidSettings or ConfigFileError, and then nothing has changed.

        Without an ``await`` on purpose. So two changes cannot mix, and the file is read right before it is written: what F1 or the
        user changed in it since the page was opened is kept. It is small, and the memory's database belongs to this thread.
        """
        raw, saved = read_file(path)
        before = values(saved, raw)
        wanted = validate(patch, before)
        changed = [name for name, value in wanted.items() if value != before[name]]
        if changed:
            saved = write_file(path, raw, {name: wanted[name] for name in changed})
        # Also what is in the file already but not in use, because somebody edited it there.
        applied = apply_live(self.ctx.config, saved, [name for name in wanted if SETTINGS[name].live])
        hot = [name for name in wanted if name in applied or (name in changed and SETTINGS[name].live)]
        targets = {name: SETTINGS[name].restarts for name in changed}
        if any(name.startswith("memory.") or name == "model.max_prompt_tokens" for name in applied) and not self._reload_memory():
            hot = [name for name in hot if name != "memory.enabled"]
            targets.setdefault("memory.enabled", []).insert(0, "service")
        if changed:
            print(f"settings: changed {', '.join(changed)}", file=sys.stderr)  # never the values: ids, a prompt
        return {
            "ok": True,
            "restart_required": [name for name, who in targets.items() if who],
            "hot_reloaded": hot,
            "restart_targets": _by_target(targets.items()),
        }

    def _reload_memory(self) -> bool:
        """The store has copied these when it was made. As F1 does it in the terminal: ``ChatApp._reload_memory``.

        False if the memory was switched on but its database cannot be opened. It stays off then, until the service starts again.
        """
        memory, config = self.ctx.memory, self.ctx.config
        if memory is None:
            return True
        memory.recent_buffer_size = config.memory.recent_buffer_size
        memory.summarize_every_n_turns = config.memory.summarize_every_n_turns
        memory.retrieval_top_k = config.memory.retrieval_top_k
        memory.max_prompt_tokens = config.model.max_prompt_tokens
        if config.memory.enabled and memory.connection is None:
            try:
                memory._init_db()  # noqa: SLF001 - as F1 does
            except Exception as exc:  # noqa: BLE001 - it is saved, and the next start will say what is wrong
                print(f"settings: the memory could not be switched on ({type(exc).__name__})", file=sys.stderr)
                config.memory.enabled = False
                return False
        memory.enabled = config.memory.enabled
        return True


def _by_target(targets: Iterable[tuple[str, list[str]]]) -> dict[str, list[str]]:
    found: dict[str, list[str]] = {}
    for name, who in targets:
        for target in who:
            found.setdefault(target, []).append(name)
    return found


def _error(status: int, code: str, message: str) -> web.Response:
    return web.json_response({"error": code, "message": message}, status=status, headers=HEADERS)


def setup(ctx: FeatureContext) -> SettingsAPI:
    return SettingsAPI(ctx)
