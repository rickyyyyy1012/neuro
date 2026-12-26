"""Refuse a commit that has real Discord ids in it. Run by git's pre-commit hook; ``--install`` puts that in place.

The real ids are in the user's own ``config.toml`` only, which is tracked with zeros. A "commit all" took them to a public
repository once (2026-12-26). It looks at what is staged, not at the files, and never prints an id.
"""

from __future__ import annotations

from pathlib import Path
import re
import subprocess
import sys

ROOT = Path(__file__).resolve().parent.parent
ID = re.compile(r"(?<!\d)\d{17,20}(?!\d)")
HOOK = """#!/bin/sh
# Made by scripts/check_ids.py --install
[ -f scripts/check_ids.py ] || exit 0
exec python scripts/check_ids.py
"""


def git(root: Path, *args: str) -> str:
    done = subprocess.run(["git", *args], cwd=root, capture_output=True, check=True)
    return done.stdout.decode("utf-8", "replace")


def problems(root: Path) -> list[str]:
    """What is wrong with the staged files, in words without the ids."""
    found = []
    staged = git(root, "ls-files", "--", "config.toml").strip()
    if staged and ID.search(git(root, "show", ":config.toml")):
        found.append("config.toml has Discord ids in it")
    own = root / "config.toml"
    real = set(ID.findall(own.read_text(encoding="utf-8", errors="replace"))) if own.exists() else set()
    name = "?"
    for line in git(root, "diff", "--cached", "--unified=0", "--no-ext-diff").splitlines():
        if line.startswith("+++ "):
            name = line[4:].removeprefix("b/")
        elif line.startswith("+") and name != "config.toml" and real & set(ID.findall(line)):
            found.append(f"{name} has one of your Discord ids in it")
    return list(dict.fromkeys(found))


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
    if found:
        print("Take the file out of the commit: git restore --staged <file>", file=sys.stderr)
    return 1 if found else 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
