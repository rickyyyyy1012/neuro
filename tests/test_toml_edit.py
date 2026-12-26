"""Changing values in config.toml keeps its comments. The file must always say exactly what was asked for."""

from __future__ import annotations

import copy
from pathlib import Path
import random
import tomllib
from typing import Any

import pytest

from core.config import load_config, save_config, write_toml
from core.toml_edit import _same, updated_text
import tomli_w

REPO = Path(__file__).resolve().parent.parent
TEXT = '''# my settings
[model]
default = "a # not a comment"   # which model
'quoted key' = 'C:\\dir'

[discord] # ids
owner_user_id = 123456789012345678 # me
channels = {} # channel -> chat
phrases = [
    "look",  # one
    "see",
]
long = """first
[not a table]
x = 1 # nor a comment\\""""" # after it

[memory.summaries] # each person
enabled = true

# the end
'''


def changed(text: str, change: Any) -> tuple[str, dict[str, Any]]:
    data = tomllib.loads(text)
    change(data)
    return updated_text(text, data), data


def set_to(section: str, key: str, value: Any) -> Any:
    return lambda data: data.setdefault(section, {}).update({key: value})


def test_nothing_changes_without_a_change() -> None:
    assert updated_text(TEXT, tomllib.loads(TEXT)) == TEXT
    assert updated_text("", {}) == ""


@pytest.mark.parametrize("change, old, new", [
    (set_to("model", "default", 'b "c"'), '"a # not a comment"', '"b \\"c\\""'),
    (set_to("discord", "owner_user_id", 987654321098765432), "123456789012345678", "987654321098765432"),
    (set_to("discord", "channels", {"11": "One", "2 2": "Two"}), "{}", '{ 11 = "One", "2 2" = "Two" }'),
    (set_to("discord", "phrases", ["see", "x, y"]), '    "look",  # one\n    "see",\n', '    "see",\n    "x, y",\n'),
    (set_to("discord", "phrases", []), '[\n    "look",  # one\n    "see",\n]', "[]"),
    (set_to("model", "quoted key", ""), "'C:\\dir'", '""'),
    # A new key comes behind the last one of its table, before the comments that belong to the next.
    (set_to("model", "fallback", 1.5), "'C:\\dir'\n", "'C:\\dir'\nfallback = 1.5\n"),
    (set_to("discord", "last", True), "# after it\n", "# after it\nlast = true\n"),
    (lambda data: data["memory"]["summaries"].update(every=3), "enabled = true\n", "enabled = true\nevery = 3\n"),
    (lambda data: data["discord"].pop("owner_user_id"), "owner_user_id = 123456789012345678 # me\n", ""),
    (set_to("ui", "theme", "mono"), "# the end\n", '# the end\n\n[ui]\ntheme = "mono"\n'),
    (set_to("memory", "enabled", False), "# the end\n", "# the end\n\n[memory]\nenabled = false\n"),
    (lambda data: data["discord"].update(long="one\ntwo"), TEXT[TEXT.index('"""') : TEXT.index(" # after it")], '"one\\ntwo"'),
])
def test_only_the_line_of_the_value_changes(change: Any, old: str, new: str) -> None:
    assert TEXT.count(old) == 1
    text, data = changed(TEXT, change)
    assert text == TEXT.replace(old, new) and _same(tomllib.loads(text), data)


def test_windows_line_breaks_stay(tmp_path: Path) -> None:
    path = tmp_path / "config.toml"
    path.write_bytes(b"[a] # one\r\nx = 1 # two\r\nlist = [\r\n  1,\r\n]\r\n# end")
    write_toml(path, {"a": {"x": 2, "list": [1, 2], "y": "new"}, "b": {"z": 1}})
    assert path.read_bytes() == (
        b"[a] # one\r\nx = 2 # two\r\nlist = [\r\n    1,\r\n    2,\r\n]\r\ny = \"new\"\r\n# end\r\n\r\n[b]\r\nz = 1\r\n"
    )


def test_a_value_of_another_type_is_a_change() -> None:
    """In Python 1 == 1.0 == True, but not in the file."""
    assert updated_text("x = 1 # c\n", {"x": 1.0}) == "x = 1.0 # c\n"
    assert updated_text("x = [1] # c\n", {"x": [True]}) == "x = [true] # c\n"


@pytest.mark.parametrize("text, data", [
    ("a.b = 1 # c\n", {"a": {"b": 1, "c": 2}}),  # a table of dotted keys cannot be added to with a header
    ("[[a]] # c\nx = 1\n", {"a": [{"x": 2}]}),
    ("[a] # c\nx = 1\n[b]\n", {"b": {}}),  # a whole table less
    ("[a] # c\nx = 1\n", {"a": 5}),
    ("[a # broken\n", {"a": {"x": 1}}),
    ("\ufeffx = 1\n", {"x": 1}),
])
def test_what_it_cannot_do_is_written_new(text: str, data: dict[str, Any]) -> None:
    assert updated_text(text, data) == tomli_w.dumps(data)


# Not the committed config.toml: that one may have lost its comments, and then this would check nothing.
COMMENTED = """\
# Settings of Neuro. Lines like this one must stay.

[model]  # which one answers
default = "some-model"  # the first choice
fallback = ""
temperature = 0.9  # 0 to 2
thinking_level = "LOW"

# Who talks to her
[discord]
owner_user_id = 0  # a number of 18 digits
owner_name = "Sam"
channels = {}  # channel id -> chat
voice_enabled = true  # false: never in a call
screen_trigger_phrases = ["look at this", "see my screen"]  # said by the owner only

[idle]
# seconds
quiet_after_s = 90.0  # after the last message
max_per_hour = 4

[quota]
daily_limit = 500  # per model
reserve = 50

# Copies of memory and chats
[backup]
enabled = true  # strongly advised
every_hours = 1.0
keep = 14  # days
path = "backups"  # below the project
"""


def test_random_changes_always_end_in_what_was_asked_for() -> None:
    """A commented file through a few hundred changes in a row: the values are right, and no comment gets lost."""
    rng = random.Random(7)
    text = COMMENTED
    comments = sorted(line.partition("#")[2] for line in text.splitlines() if "#" in line)
    assert len(comments) == 16
    kinds = [
        lambda: rng.randrange(10**18, 10**19 - 1) // 10, lambda: rng.random() * 100, lambda: rng.random() < 0.5, lambda: "",
        lambda: rng.choice(['say "hi"', "it's", "a = 1", "[x]", "back\\slash", "zwei\nZeilen", "émoji 🙂", "tab\t."]),
        lambda: [f"text {n}" for n in range(rng.randrange(4))],
        lambda: {str(rng.randrange(10**17, 10**18)): "Chat" for _ in range(rng.randrange(3))},
    ]
    data = tomllib.loads(text)
    for step in range(300):
        section = rng.choice([name for name in data])
        table = data[section]
        key = rng.choice([name for name in table if not isinstance(table[name], dict)] + [f"new{step}"])
        table[key] = rng.choice(kinds)() if key not in table or rng.random() < 0.3 else rng.choice(kinds[:5])()
        before = copy.deepcopy(data)
        text = updated_text(text, data)
        assert _same(tomllib.loads(text), data) and _same(data, before)
    assert sorted(line.partition("#")[2] for line in text.splitlines() if "#" in line) == comments


def test_the_ids_survive_a_save_from_the_terminal(tmp_path: Path) -> None:
    path = tmp_path / "config.toml"
    path.write_text(TEXT.replace("{}", '{ 111111111111111111 = "Companion" }'), encoding="utf-8")
    config, before = load_config(path), tomllib.loads(path.read_text(encoding="utf-8"))
    save_config(config, path)  # every section that ``AppConfig.to_dict`` has
    after = path.read_text(encoding="utf-8")
    saved = tomllib.loads(after)
    for name, value in before["discord"].items():
        assert _same(saved["discord"][name], value)
    assert "owner_user_id = 123456789012345678 # me\n" in after and "# channel -> chat" in after and "# the end" in after
