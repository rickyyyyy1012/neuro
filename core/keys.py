"""Secrets in the OS credential store. Environment variables come first; the callers check those."""

from __future__ import annotations


def stored_secret(service: str, username: str) -> str:
    """The stored value, or "" if there is none, or no usable store."""
    try:
        import keyring

        return (keyring.get_password(service, username) or "").strip()
    except Exception:  # noqa: BLE001 - no keyring package, no backend, a locked store, ...
        return ""
