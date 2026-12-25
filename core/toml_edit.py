"""Changing values in a TOML file without losing its comments, order and layout.

``updated_text(text, data)`` is ``text`` with only those lines changed that differ from ``data``. The result is parsed again, and if it
does not say exactly the same as ``data``, or if the change is one that is not handled here, all of it is written new by tomli-w,
without comments. So the file always means what was asked for.
"""

from __future__ import annotations

from collections.abc import Iterator, Mapping
from dataclasses import dataclass, field
import tomllib
from typing import Any

import tomli_w

Path = tuple[str, ...]


class _Unsure(Exception):
    """This change is not one of the simple ones."""


@dataclass(slots=True)
class _Table:
    """``[path]`` and what is under it. ``end`` is behind its last line with a value, or behind the header."""

    path: Path
    end: int


@dataclass(slots=True)
class _Entry:
    """``key = value  # comment``: ``start`` to ``end`` are its lines, ``value`` to ``value_end`` the value alone."""

    path: Path
    start: int
    value: int
    value_end: int
    end: int


@dataclass(slots=True)
class _File:
    tables: list[_Table] = field(default_factory=list)  # the first one is the top of the file, without a header
    entries: list[_Entry] = field(default_factory=list)


# -------------------------------------------------------------------- reading


def _line_end(text: str, at: int) -> int:
    """Behind the line break that ends the line of ``at``."""
    found = text.find("\n", at)
    return len(text) if found < 0 else found + 1


def _string_end(text: str, at: int) -> int:
    quote = text[at]
    closing = quote * 3 if text.startswith(quote * 3, at) else quote
    at += len(closing)
    while not text.startswith(closing, at):
        if at >= len(text):
            raise _Unsure
        at += 2 if quote == '"' and text[at] == "\\" else 1
    at += len(closing)
    while len(closing) == 3 and text.startswith(quote, at):  # up to two quotes right before the closing ones belong to the text
        at += 1
    return at


def _value_end(text: str, at: int) -> int:
    """Behind the value that starts at ``at``: before its comment or the end of the line, without the spaces."""
    start, depth = at, 0
    while at < len(text):
        char = text[at]
        if char in "\"'":
            at = _string_end(text, at)
            continue
        if char == "#" and depth:
            at = _line_end(text, at)
            continue
        if char in "#\n" and not depth:
            break
        depth += (char in "[{") - (char in "]}")
        at += 1
    return start + len(text[start:at].rstrip())


def _equals(text: str, at: int) -> int:
    """Where the ``=`` behind the key at ``at`` is."""
    while at < len(text) and text[at] not in "=\n":
        at = _string_end(text, at) if text[at] in "\"'" else at + 1
    if not text.startswith("=", at):
        raise _Unsure
    return at


def _path(line: str) -> Path:
    """The names in ``[a."b c"]`` or ``a."b c" = 0``."""
    names, inside = [], tomllib.loads(line)
    while isinstance(inside, dict) and inside:
        [(name, inside)] = inside.items()
        names.append(name)
    return tuple(names)


def _read(text: str) -> _File:
    """Where everything is in ``text``, which must be valid TOML."""
    table = _Table((), 0)
    file, at = _File([table]), 0
    while at < len(text):
        line = text[at : _line_end(text, at)]
        first = at + len(line) - len(line.lstrip())
        if not line.strip() or text[first] == "#":
            at += len(line)
        elif text[first] == "[":
            closing = _value_end(text, first)
            header, at = text[first:closing], _line_end(text, closing)
            # The same names come again and again under ``[[a]]``. To the outside that is one list, so no change is looked for in it.
            table = _Table((header,) if header.startswith("[[") else _path(header), at)
            file.tables.append(table)
        else:
            equals = _equals(text, first)
            value = equals + 1
            while text[value] in " \t":
                value += 1
            value_end = _value_end(text, value)
            start, at = at, _line_end(text, value_end)
            file.entries.append(_Entry(table.path + _path(text[first:equals] + "= 0"), start, value, value_end, at))
            table.end = at
    return file


# -------------------------------------------------------------------- writing


def _same(one: Any, other: Any) -> bool:
    """Equal, and of the same types: in Python ``1 == 1.0 == True``."""
    if type(one) is not type(other):
        return False
    if isinstance(one, dict):
        return one.keys() == other.keys() and all(_same(value, other[key]) for key, value in one.items())
    if isinstance(one, list):
        return len(one) == len(other) and all(map(_same, one, other))
    return repr(one) == repr(other)  # also for nan, which is not equal to itself


def _literal(value: Any, *, lines: bool = False, newline: str = "\n") -> str:
    """The value as TOML, on one line, or a list with ``lines`` on one line each."""
    if isinstance(value, dict):
        return "{ " + ", ".join(f"{_key(key)} = {_literal(item)}" for key, item in value.items()) + " }" if value else "{}"
    if isinstance(value, list):
        items = [_literal(item) for item in value]
        return newline.join(["[", *(f"    {item}," for item in items), "]"]) if lines and items else f"[{', '.join(items)}]"
    return tomli_w.dumps({"v": value}).removeprefix("v = ").rstrip("\n")


def _key(name: str) -> str:
    return tomli_w.dumps({name: 0}).removesuffix(" = 0\n")


def _differences(old: Mapping[str, Any], new: Mapping[str, Any], path: Path = ()) -> Iterator[Path]:
    """The path of each value that was added, changed or removed."""
    for name in [*old, *(name for name in new if name not in old)]:
        before, after = old.get(name), new.get(name)
        if name in old and name in new and isinstance(before, dict) and isinstance(after, dict):
            yield from _differences(before, after, (*path, name))
        elif name not in old or name not in new or not _same(before, after):
            yield (*path, name)


def _at(data: Any, path: Path) -> Any:
    for name in path:
        data = data[name]
    return data


def _has(data: Any, path: Path) -> bool:
    try:
        _at(data, path)
    except KeyError:
        return False
    return True


def _edited(text: str, old: dict[str, Any], new: dict[str, Any]) -> str:
    file = _read(text)
    newline = "\r\n" if "\r\n" in text else "\n"
    edits: dict[tuple[int, int], str] = {}  # (start, end) in ``text`` -> what comes there
    added: dict[Path, dict[str, Any]] = {}  # tables that are not in the file yet
    for path in _differences(old, new):
        entry = next((entry for entry in file.entries if entry.path == path[: len(entry.path)]), None)
        if entry is not None and _has(new, entry.path):  # also a change inside of ``{...}``: all of it is written again
            as_lines = "\n" in text[entry.value : entry.value_end]
            edits[entry.value, entry.value_end] = _literal(_at(new, entry.path), lines=as_lines, newline=newline)
        elif entry is not None:
            edits[entry.start, entry.end] = ""
        elif not _has(new, path):
            raise _Unsure  # a whole table that is gone
        elif isinstance(_at(new, path), dict):
            added[path] = _at(new, path)
        else:
            *parent, name = path
            table = next((table for table in file.tables if table.path == tuple(parent)), None)
            if table is None:
                added.setdefault(tuple(parent), {})[name] = _at(new, path)
                continue
            before = edits.get((table.end, table.end), "")
            if not before and table.end and not text[: table.end].endswith("\n"):
                before = newline
            edits[table.end, table.end] = f"{before}{_key(name)} = {_literal(_at(new, path))}{newline}"
    for (start, end), replacement in sorted(edits.items(), reverse=True):
        text = text[:start] + replacement + text[end:]
    for path, values in added.items():
        nested: dict[str, Any] = values
        for name in reversed(path):
            nested = {name: nested}
        block = tomli_w.dumps(nested).replace("\n", newline)
        text += ("" if not text or text.endswith("\n") else newline) + (newline if text else "") + block
    return text


def updated_text(text: str, data: Mapping[str, Any]) -> str:
    """``text``, a TOML file, with the values of ``data``: nothing more, nothing less. Never raises because of ``text``."""
    plain = tomli_w.dumps(data)
    wanted = tomllib.loads(plain)
    try:
        edited = _edited(text, tomllib.loads(text), wanted)
        return edited if _same(tomllib.loads(edited), wanted) else plain
    except (_Unsure, ValueError, LookupError, RecursionError):  # ValueError: not TOML, before or after
        return plain
