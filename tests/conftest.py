"""The tests do not depend on the personalities that the user has in ``memory/personalities.toml``: they get the default and one of ours."""

from __future__ import annotations

import sys

import pytest

from core.personality import DEFAULT, PERSONALITIES, Personality

for _name in set(PERSONALITIES) - {DEFAULT}:
    del PERSONALITIES[_name]
PERSONALITIES["sunny"] = Personality(
    who="the user's sunny AI friend: happy, open and warm.",
    manner="""\
- Be glad about good news.
- When the user is sad or serious, be gentle.""",
    switched="The sun is out.",
)


@pytest.fixture(autouse=True)
def _discord_failures_are_final(monkeypatch: pytest.MonkeyPatch) -> None:
    """What Discord refuses in a test is not tried again for minutes. A test of that sets its own pauses."""
    if (messages := sys.modules.get("discord_bot.messages")) is not None:
        monkeypatch.setattr(messages, "SEND_RETRIES_S", ())
