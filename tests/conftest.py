"""The tests do not depend on the personalities that the user has in ``memory/personalities.toml``: they get the default and one of ours."""

from __future__ import annotations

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
