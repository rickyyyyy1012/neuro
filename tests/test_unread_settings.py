"""Settings in config.toml that nothing reads are named when the service starts."""

from __future__ import annotations

import tomllib

from core.settings_schema import unread
from scripts.check_ids import ROOT, git


def test_the_committed_config_is_all_read() -> None:
    assert unread(tomllib.loads(git(ROOT, "show", ":config.toml"))) == []


def test_old_names_and_typing_mistakes_are_named_without_their_values() -> None:
    raw = tomllib.loads(
        '[backup]\ninterval_hours = 24\nkeep = 3\n[deployment]\nmode = "x"\n[memory.summaries]\nenabled = true\nenabld = true\n'
        '[discord]\nguild_id = 1\n[discord.channels]\n1 = "a chat"\n')
    assert unread(raw) == ["backup.interval_hours", "deployment", "memory.summaries.enabld"]
