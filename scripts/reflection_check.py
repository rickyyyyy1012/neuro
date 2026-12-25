"""Manual check of the nightly reflection: two made-up days with the real model, printed with the evidence.

Not a pytest test: it spends 2 Gemini requests (a few more if one is retried). The first day has a pattern and a clear reaction to
find. The second has nothing in it, so the best answer is an empty one.

    service/.venv/Scripts/python scripts/reflection_check.py

It uses temporary folders, never ``memory/``. The requests are logged as ``reflection``, so that they count.
"""

from __future__ import annotations

import asyncio
from datetime import datetime, timedelta
from pathlib import Path
import sys
import tempfile

REPO_ROOT = Path(__file__).resolve().parent.parent
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from core.config import load_config
from core.features._registry import FeatureContext
from core.features.reflection import setup
from core.memory import MemoryStore
from providers.gemini import GeminiProvider

FACTS = ("The user is building a recipe website.", "The user promised to show the website to a client on Friday.",
         "The user skipped climbing on Tuesday to work on the website.", "The user loves climbing.")
TELLING = (
    ("still on the website lol", "Shocking. The website, again."), ("skipping climbing again today, the import is broken", "The wall will miss you."),
    ("client wants to see it friday and im not ready", "Then what is missing?"), ("just the import. and the search. and the login", "So, the website."),
    ("haha ok that was good", "I have my moments."), ("i should have started earlier, i always do this", "Past you is a menace."),
    ("LMAO true", "Blame them, not me."), ("can we not talk about sleep please", "You should really go to bed, though."),
    ("i said stop with the sleep thing", "Fine. No more bedtime."), ("ok import works now!!", "One down. Search next?"),
    ("yes, good plan", "Start with the title field."), ("thats actually helpful thanks", "Do not tell anyone."),
)
ORDINARY = (
    ("hi", "Hello."), ("what time is it in tokyo", "Past midnight."), ("ok", "Glad to help."), ("roll a d20", "Seven."), ("again", "Twelve."),
    ("nice", "I know."), ("whats 15% of 80", "Twelve."), ("thx", "Any time."), ("brb", "Fine."), ("back", "Welcome back."),
)


async def day(name: str, facts: tuple[str, ...], said: tuple[tuple[str, str], ...]) -> None:
    config = load_config(REPO_ROOT / "config.toml")
    now = datetime.now().astimezone().replace(hour=3, minute=5)
    with tempfile.TemporaryDirectory() as folder:
        memory = MemoryStore(config, embedder=lambda _text: [1.0, 0.0], embedding_dim=2, base_dir=folder)
        try:
            for fact in facts:
                memory.add_fact(fact)
            for number, (text, reply) in enumerate(said):
                memory.learned.log_for_reflection(text, reply, (now - timedelta(hours=5) + number * timedelta(minutes=12)).isoformat())
            feature = setup(FeatureContext(config, GeminiProvider(config), None, memory, memory_dir=memory.memory_dir,
                                           logs_dir=Path(folder) / "logs"))
            await feature.tick(now)
            print(f"=== {name}\n{feature.log_path.read_text(encoding='utf-8')}")
            for path in sorted((memory.memory_dir / "reflections").glob("*.md")):
                print(f"--- {path.name}\n{path.read_text(encoding='utf-8')}")
        finally:
            memory.close()


async def main() -> None:
    await asyncio.gather(day("a telling day", FACTS, TELLING), day("an ordinary day", (), ORDINARY))


if __name__ == "__main__":
    sys.stdout.reconfigure(encoding="utf-8")
    asyncio.run(main())
