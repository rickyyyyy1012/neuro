"""Secrets in the OS credential store. Environment variables come first; the callers check those."""

from __future__ import annotations

from core.config import is_hosted


def stored_secret(service: str, username: str) -> str:
    """The stored value, or "" if there is none, there is no usable store, or this is a hosted deployment."""
    try:
        if is_hosted():
            return ""
        import keyring

        return (keyring.get_password(service, username) or "").strip()
    except Exception:  # noqa: BLE001 - no keyring package, no backend, a locked store, ...
        return ""
