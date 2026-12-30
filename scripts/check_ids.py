"""Refuse a commit that has real Discord ids in it. Run by git's pre-commit hook; ``--install`` puts that in place.

The real ids are in the user's own ``config.toml`` only, which is tracked with zeros. A "commit all" took them to a public
repository once (2026-12-26). It looks at what is staged, not at the files, and never prints an id.

A git worktree has a ``config.toml`` with zeros of its own, so the ids are also read from the main checkout. What is staged is read
as the bytes that git stores: a diff leaves out files that git calls binary, such as UTF-16, and shows what the user's settings make of it.
"""

from __future__ import annotations

from collections.abc import Iterable
import os
from pathlib import Path
import re
import subprocess
import sys

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from core.files import read_if_there

ID = re.compile(r"(?<!\d)\d{17,20}(?!\d)")
SUBMODULE = "160000"  # its "content" is a commit of another repository
HOOK = """#!/bin/sh
# Made by scripts/check_ids.py --install
[ -f scripts/check_ids.py ] || exit 0
exec python scripts/check_ids.py
"""


def git_bytes(root: Path, *args: str, stdin: bytes = b"") -> bytes:
    """With the environment as it is: git tells a hook in there which index is committed, which is not always the usual one."""
    return subprocess.run(["git", *args], cwd=root, input=stdin, capture_output=True, check=True).stdout


def git(root: Path, *args: str) -> str:
    return git_bytes(root, *args).decode("utf-8", "replace")


def real_ids(root: Path) -> set[str]:
    """Those in the ``config.toml`` of this checkout and of the main one. OSError if one is there but cannot be read."""
    main = git_bytes(root, "worktree", "list", "--porcelain").split(b"\n", 1)[0].removeprefix(b"worktree ")  # always the first
    texts = [read_if_there(folder / "config.toml", errors="replace") for folder in {root, Path(os.fsdecode(main))}]
    return {found for text in texts for found in ID.findall(text or "")}


def staged_changes(root: Path) -> list[tuple[str, str, str]]:
    """``(name, new, old)`` for each file that the commit adds or changes, with the git ids of its contents. ``old`` is "" for a new file."""
    parts = git(root, "diff-index", "--cached", "--raw", "--no-abbrev", "--no-renames", "-z", _last_commit(root)).split("\0")
    changes = []
    for about, name in zip(parts[::2], parts[1::2]):
        _old_mode, mode, old, new, status = about.removeprefix(":").split(" ")
        if status != "D" and mode != SUBMODULE:
            changes.append((name, new, "" if status == "A" else old))
    return changes


def _last_commit(root: Path) -> str:
    """What to compare with: git's empty folder before the first commit."""
    done = subprocess.run(["git", "rev-parse", "-q", "--verify", "HEAD"], cwd=root, capture_output=True)
    return "HEAD" if done.returncode == 0 else git(root, "hash-object", "-t", "tree", "--stdin").strip()


def contents(root: Path, names: Iterable[str]) -> dict[str, bytes]:
    """The bytes of each object, all from one git process. What does not exist is left out."""
    wanted = [name for name in dict.fromkeys(names) if name]
    raw = git_bytes(root, "cat-file", "--batch", stdin="".join(f"{name}\n" for name in wanted).encode())
    found, at = {}, 0
    for name in wanted:
        end = raw.index(b"\n", at)
        about, at = raw[at:end].split(b" "), end + 1
        if about[-1] != b"missing":  # else: <git id> <type> <size>
            size = int(about[-1])
            found[name], at = raw[at:at + size], at + size + 1
    return found


def count(ids: Iterable[str], data: bytes) -> dict[str, int]:
    """How often each id is in ``data``, as plain text (UTF-8 and its relatives), UTF-16 or UTF-32."""
    return {one: sum(data.count(gap.join(bytes([digit]) for digit in one.encode())) for gap in (b"", b"\0", b"\0\0\0")) for one in ids}


def problems(root: Path) -> list[str]:
    """What is wrong with the staged files, in words without the ids."""
    try:
        real = real_ids(root)
    except OSError as exc:  # to say nothing would be to say that all is well
        return [f"config.toml cannot be read now ({type(exc).__name__}), so nobody knows which ids to look for. Try again in a moment"]
    changes = staged_changes(root)
    stored = contents(root, [":config.toml", *(oid for _name, new, old in changes for oid in (new, old))])
    found = []
    if ID.search(stored.get(":config.toml", b"").replace(b"\0", b"").decode("utf-8", "replace")):
        found.append("config.toml has Discord ids in it")
    for name, new, old in changes:
        shown = "".join(c if c.isprintable() else "?" for c in re.sub(r"\d{17,}", "<id>", name))
        if not old and any(one in name for one in real):
            found.append(f"the name of {shown} has one of your Discord ids in it")
        before = count(real, stored.get(old, b""))  # what was committed long ago does not stop work on the rest of the file
        if name != "config.toml" and any(n > before[one] for one, n in count(real, stored.get(new, b"")).items()):
            found.append(f"{shown} has one of your Discord ids in it")
    return found


def install(root: Path) -> str:
    """Never replaces a hook that somebody else made."""
    hook = root / git(root, "rev-parse", "--git-path", "hooks").strip() / "pre-commit"
    if hook.exists() and hook.read_text(encoding="utf-8", errors="replace") != HOOK:
        return f"There is another pre-commit hook already, left alone: {hook}"
    hook.parent.mkdir(parents=True, exist_ok=True)
    hook.write_text(HOOK, encoding="utf-8", newline="\n")
    hook.chmod(0o755)
    return "Installed. A commit with your Discord ids in it is refused from now on."


def main(argv: list[str]) -> int:
    if "--install" in argv:
        print(install(ROOT))
        return 0
    found = problems(ROOT)
    for problem in found:
        print(f"Commit refused: {problem}.", file=sys.stderr)
    if any(problem.endswith(" in it") for problem in found):
        print("Take the file out of the commit: git restore --staged <file>", file=sys.stderr)
    return 1 if found else 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
