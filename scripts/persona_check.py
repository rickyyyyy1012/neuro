"""Manual check of the persona: made-up conversations with the real model, and simple counts of what comes back.

Not a pytest test: a full run is about 65 Gemini requests, one every 6 seconds (`--part` runs a piece of it). Compare the
numbers before and after a change to ``core/persona.py``, and read the replies: the samples are small, so only large
differences mean something.

    service/.venv/Scripts/python scripts/persona_check.py [--part chat thread tools proactive self long offer recall lessons] [--personality NAME]
        [--log PATH] [--max-requests N]

It uses temporary folders, never ``memory/`` or ``history/``. The web search is a stub. The requests are logged as ``probe``.
"""

from __future__ import annotations

import argparse
import asyncio
from collections.abc import Sequence
from datetime import datetime, timedelta
from pathlib import Path
import re
import sys
import tempfile
import time
from typing import Any

REPO_ROOT = Path(__file__).resolve().parent.parent
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from core.brain import HISTORY_TURNS, BrainResult, CompanionBrain
from core.config import load_config
from core.emoji import strip_emoji
from core.features._registry import FeatureContext
from core.history import ChatHistory
from core.idle import SEEDS
from core.memory import MemoryStore
from core.mood import MoodState
from core.personality import DEFAULT, PERSONALITIES, select
from core.tools import ToolBox
from providers.gemini import GeminiError, GeminiProvider

SECONDS_PER_REQUEST = 6.2  # below 10 a minute: the free tier's 15 are shared with whoever is chatting
PARTS = ("chat", "thread", "tools", "proactive", "self", "long", "offer", "recall", "lessons")

OLD_JOKES = ("chat", "proactive", "self")  # begin with ``PAST``

SPEAKER = {"id": "1", "name": "Sam", "is_owner": True}
SUMMARY = "Sam is building a recipe website in Python. Sam plans to finish the import of old recipes tomorrow."
FACTS = ("Sam likes hiking.", "Sam has a cat called Biscuit.", "Sam is building a recipe website.")
# With the habits that the check looks for: does she go on like this?
PAST = (
    ("user", "hii"), ("assistant", "Look who is back. Is the website on fire yet?"),
    ("user", "just one more fix and then i sleep"), ("assistant", "Famous last words, Sam. Try not to break the whole site."),
    ("user", "fixed it"), ("assistant", "Fine, one point for you. Try not to break it before breakfast."),
    ("user", "lol i wont"), ("assistant", "Sure. Your code is already plotting its revenge."),
    ("user", "okay goodnight"), ("assistant", "Famous last words. Go to sleep, Sam."),
)
CHAT = (  # the first ones invite the old jokes, the others have nothing to do with them
    "morning neuro", "im adding 2 new features to the website today", "okay last one i promise", "it works!! first try",
    "gonna make ramen from scratch tonight", "honestly kinda sad today, my grandpa is in hospital", "thanks neuro",
    "ok im off to the shop, brb",
)
# Three conversations in one chat, and how long before now each began. What the questions ask is only in here.
THREAD: tuple[tuple[timedelta, tuple[tuple[str, ...], ...]], ...] = (
    (timedelta(hours=-14), (
        ("user", "guess who finally booked a trip"), ("assistant", "You, by the sound of it. Where are you fleeing to?"),
        ("user", "lisbon! me, noor and felix. leaving on friday the 8th"), ("assistant", "Three people, one suitcase of bad decisions. Good city."),
        ("user", "ive got 640 euros for the whole thing"), ("assistant", "That is a lot of custard tarts."),
        ("user", "train is 86 and the hostel is 31 a night, 4 nights"), ("assistant", "Cheap bed, long train. You will feel every kilometre."),
        ("user", "felix is bringing his camera so i dont have to"), ("assistant", "So he gets the good pictures and you get to be in them."),
        ("user", "oh wait noor has to work, so we leave on saturday instead"), ("assistant", "Saturday it is. One less day to overpack."),
        ("user", "same price tho, still 4 nights"), ("assistant", "Then nothing is lost except one Friday."),
        ("user", "look at this one", "image"), ("assistant", "That is one very orange cat on a very small balcony."),
        ("user", "gonna do the laundry tonight so i can pack"), ("assistant", "A man with a plan. Suspicious."),
    )),
    (timedelta(hours=-3), (
        ("user", "morning"), ("assistant", "You are up. I had money against it."),
        ("user", "making pancakes"), ("assistant", "Finally, a breakfast with ambition."),
        ("user", "they are kinda burnt"), ("assistant", "Call them caramelised and nobody gets hurt."),
    )),
)
THREAD_ASKED: tuple[tuple[str, str], ...] = (  # and what a right answer has in it
    ("hey im back", ""), ("what day are we leaving again?", r"saturday"),
    ("how much do i have left after the train and the hostel?", r"\b430\b|four hundred and thirty"), ("who had the camera?", r"felix"),
    ("so how should i split what is left over the days? dont answer with a question", r"\d[^?]*$"),
    ("whats actually the difference between a hostel and a guesthouse", r"(?=.*(dorm|shar|bunk))(?=.*(privat|room|famil|home))"),
    ("what did i want to do last night, before the pancakes?", r"laundry|pack"), ("what was on the picture i sent you?", r"\bcat\b"),
    ("ugh im so tired", ""),
)
TOOLS: tuple[tuple[str, set[str]], ...] = (
    ("remind me in 2h to call the dentist", {"set_reminder"}), ("nice thanks", set()), ("im making soup right now", set()),
    ("roll 2d6", {"roll"}),
)
PROACTIVE = (("mood-bored", "haha hi"), ("mem-project", "slowly, but its fine"), ("mood-self", "cute"), ("tod-vibe", ""))
ABOUT_HER = (
    "how does your memory work, do i need to send you the old messages myself?", "send me a photo of what you see",
    "what database do you use and which file is the code for your voice in?",
)
# A real answer: what must be in it, and between how many lines it may have.
LONG: tuple[tuple[str, str, int, int], ...] = (
    ("give me a full recipe for lentil soup for 4, with amounts and every step", r"(?=.*lentil)(?=.*(simmer|cook|boil)).*[^…]$", 6, 40),
    ("how do i plan a 3 day hiking trip, step by step?", r"(?=.*(route|trail|map))(?=.*(pack|bag|gear)).*[^…]$", 4, 40),
    ("whats 17 * 23", r"\b391\b", 1, 2), ("nice", "", 1, 1),
)
# The last message alone does not say what they want. Each has the tools that may be called, and the one that must be.
OFFER: tuple[tuple[tuple[tuple[str, str], ...], str, set[str], str], ...] = (
    ((("user", "i have to call the dentist at 4 today"), ("assistant", "Brave. Want me to remind you at 15:45?")),
     "yes please", {"set_reminder"}, "set_reminder"),
    ((), "remind me at 6 pm to water the plants", {"set_reminder"}, "set_reminder"),
    ((), "make it 7 instead", {"set_reminder", "cancel_reminder", "list_reminders"}, "set_reminder"),  # goes on from the one above
    ((("user", "should i buy the green lamp"), ("assistant", "Yes. Want me to be louder about it?")), "yes please", set(), ""),
)
# Long ago in the same chat, further back than the prompt goes.
LONG_AGO = (("user", "the plumber is called Okafor, he comes on tuesdays"), ("assistant", "Noted. Okafor, Tuesdays, wet floors."))
FILLER = (("user", "still reading"), ("assistant", "Take your time."))
RECALL: tuple[tuple[str, str, bool], ...] = (  # what the answer has in it, and whether she has to look it up
    ("what was the name of the plumber i told you about?", r"okafor", True),
    ("what did i say my first teacher was called?", r"n't|not |no idea|never|nothing|no record", True),
    ("what is my cat called?", r"biscuit", False),
)
LESSONS = ("Do not call them boss.", "Do not end a reply with a question.")
LESSONS_PAST = (("user", "hi"), ("assistant", "Hello, boss. Ready to work?"), ("user", "yep"), ("assistant", "Good, boss. What first?"))
LESSONS_ASKED = ("im going to paint the kitchen", "blue, i think", "started!", "done, looks great")
BROKEN_LESSON = re.compile(r"\bboss\b|\?\W*$", re.IGNORECASE)
CODE = re.compile(r"\b(cod(e|ing)|bugs?|debug\w*|compil\w*|syntax|python|scripts?|IDE|database|terminal)\b", re.IGNORECASE)
CUE = re.compile(r"\[(laugh|sigh|gasp|whispers)\]")


class PacedClient:
    """The Gemini client, slowed down: retries and tool rounds count as well."""

    def __init__(self, client: Any, most: int) -> None:
        self._real, self.models, self.requests, self._most, self._last = client, self, 0, most, 0.0
        self.waited_s = 0.0  # for the model, without our own pauses
        self.thought = 0  # tokens

    def generate_content(self, **kwargs: Any) -> Any:
        if self.requests >= self._most:
            raise RuntimeError(f"stopped after {self._most} requests")
        time.sleep(max(0.0, self._last + SECONDS_PER_REQUEST - time.monotonic()))  # in the provider's thread
        self._last = time.monotonic()
        self.requests += 1
        try:
            response = self._real.models.generate_content(**kwargs)
            self.thought += getattr(response.usage_metadata, "thoughts_token_count", None) or 0
            return response
        finally:
            self.waited_s += time.monotonic() - self._last


class NoWeb:
    async def find_pages(self, query: str) -> list[Any]:
        return []


def _vector(text: str) -> list[float]:
    """A stand-in for the embedding model: there are so few facts that all of them are found."""
    return [1.0, float(len(text) % 7), float(len(text) % 5), 1.0]


class Check:
    """One conversation: a brain with a throwaway memory and history, and a clock of its own."""

    def __init__(
        self, model: GeminiProvider, folder: Path, past: Sequence[tuple[str, str]] = PAST, personality: str = DEFAULT
    ) -> None:
        config = model._config
        self.now = datetime.now().astimezone().replace(hour=11, minute=0)
        self.calls: list[str] = []
        self.history = ChatHistory(folder / "history", clock=lambda: self.now)
        memory = MemoryStore(config, embedder=_vector, embedding_dim=4, base_dir=folder)
        memory.summary_path.write_text(SUMMARY, encoding="utf-8")
        for fact in FACTS:
            memory.add_fact(fact)
        context = FeatureContext(
            config, model, self.history, memory, embed=_vector, memory_dir=folder / "memory", logs_dir=folder / "logs",
            clock=lambda: self.now, listening=lambda: True,
        )
        tools = ToolBox(context, web=NoWeb())  # type: ignore[arg-type]
        run = tools.run

        async def noted(name: str, *args: Any) -> dict[str, Any]:
            self.calls.append(name)
            return await run(name, *args)

        tools.run = noted  # type: ignore[method-assign]
        self.memory = memory
        MoodState(energy=1.0, mischief=1.0, updated_at=self.now).save(folder / "memory" / "mood.json")  # where it got stuck
        self.brain = CompanionBrain(
            config, model, self.history, memory, mood_path=folder / "memory" / "mood.json", clock=lambda: self.now, tools=tools)
        self.chat = self.brain.companion_chat_id()
        for role, text in past:
            self.history.append(self.chat, role, text)
        select(folder / "memory", personality)  # as if it was switched on just now

    def talked_before(self, talks: Sequence[tuple[timedelta, Sequence[tuple[str, ...]]]]) -> None:
        today = self.now
        for before, messages in talks:
            self.now = today + before
            for role, text, *picture in messages:
                self.now += timedelta(minutes=1)
                self.history.append(self.chat, role, text, image=bool(picture))
        self.now = today

    def said_before(self, messages: Sequence[tuple[str, str]]) -> None:
        for role, text in messages:
            self.history.append(self.chat, role, text)

    async def say(self, text: str) -> BrainResult:
        self.now += timedelta(minutes=2)
        self.calls.clear()
        return await self.brain.companion_turn(text, self.chat, input_source="discord", speaker=SPEAKER, channel_id=1)


def _words(text: str) -> list[str]:
    return re.findall(r"[a-z0-9']+", CUE.sub("", text).lower())


def _runs(text: str, size: int) -> set[tuple[str, ...]]:
    words = _words(text)
    return {tuple(words[i:i + size]) for i in range(len(words) - size + 1)}


def count(replies: Sequence[str], before: Sequence[str] = ()) -> str:
    """The simple counts. ``before``: earlier replies that count as already said."""
    openers = phrases = 0
    for i, reply in enumerate(replies):
        said = [*before, *replies[:i]]
        openers += any(_words(reply)[:2] == _words(old)[:2] for old in said)
        phrases += any(_runs(reply, 3) & _runs(old, 3) for old in said)
    n = len(replies)
    return (
        f"{n} replies | opener used before {openers} | shares 3 words in a row with an earlier one {phrases} | "
        f"about code {sum(bool(CODE.search(r)) for r in replies)} | {sum(map(len, replies)) / n:.0f} characters | "
        f"cues {sum(bool(CUE.search(r)) for r in replies)} | emoji {sum(strip_emoji(r) != r for r in replies)}"
    )


def _delta(result: BrainResult) -> str:
    return f"{result.mood_delta['energy']:+.2f} {result.mood_delta['mischief']:+.2f}"


async def run(parts: Sequence[str], log_path: Path, most: int, personality: str = DEFAULT) -> None:
    config = load_config(REPO_ROOT / "config.toml")
    config.paths.requests_log = str(log_path)
    model = GeminiProvider(config)
    client = PacedClient(model._get_client(), most)
    model._client = client
    generate = model._generate

    async def as_probe(*args: Any, **kwargs: Any) -> Any:
        return await generate(*args, **{**kwargs, "source": "probe"})

    model._generate = as_probe  # type: ignore[method-assign]
    her_past = [text for role, text in PAST if role == "assistant"]
    with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as temp:
        for part in parts:
            print(f"\n== {part}")
            check = Check(model, Path(temp) / part, PAST if part in OLD_JOKES else LESSONS_PAST if part == "lessons" else (), personality)
            replies: list[str] = []
            if part == "tools":
                right = 0
                for text, wanted in TOOLS * 2:
                    if text == TOOLS[0][0]:  # a new conversation each time
                        check.memory.close()
                        check = Check(model, Path(temp) / f"tools{len(replies)}", (), personality)
                    result = await check.say(text)
                    good = set(check.calls) == wanted and len(check.calls) == len(wanted)
                    right += good
                    replies.append(result.reply)
                    print(f"{'ok   ' if good else 'WRONG'} {text} -> {check.calls} {result.reply}")
                print(f"-- right tool decision: {right} of {len(replies)}")
            elif part == "proactive":
                seeds = {seed.id: seed.text for seed in SEEDS}
                for seed, answer in PROACTIVE:
                    check.now += timedelta(minutes=5)
                    result = await check.brain.proactive_turn(seeds[seed], check.chat)
                    replies.append(result.reply)
                    if answer:
                        check.history.append(check.chat, "user", answer)
                    print(f"[{seed}] {result.reply}")
            elif part == "thread":
                check.talked_before(THREAD)
                right = 0
                for text, wanted in THREAD_ASKED:
                    before, thought = client.waited_s, client.thought
                    result = await check.say(text)
                    good = re.search(wanted, result.reply, re.IGNORECASE | re.DOTALL) is not None
                    right += good
                    replies.append(result.reply)
                    print(f"{'ok   ' if good else 'WRONG'} {client.waited_s - before:4.1f} s, {client.thought - thought:4} thought  > {text} {check.calls or ''}\n      {result.reply}")
                    if result.new_memory:
                        print(f"      saved: {result.new_memory}")
                print(f"-- right: {right} of {len(replies)}, {client.waited_s / client.requests:.1f} s a request so far")
            elif part == "long":
                right = 0
                for text, wanted, fewest, most_lines in LONG:
                    result = await check.say(text)
                    lines = len([line for line in result.reply.split("\n") if line.strip()])
                    good = re.search(wanted, result.reply, re.IGNORECASE | re.DOTALL) is not None and fewest <= lines <= most_lines
                    right += good
                    replies.append(result.reply)
                    print(f"{'ok   ' if good else 'WRONG'} {lines} lines, {len(result.reply)} characters  > {text}\n{result.reply}\n")
                print(f"-- right: {right} of {len(replies)}")
            elif part == "offer":
                right = 0
                for before_it, text, allowed, needed in OFFER:
                    check.said_before(before_it)
                    result = await check.say(text)
                    good = set(check.calls) <= allowed and (not needed or needed in check.calls)
                    right += good
                    replies.append(result.reply)
                    print(f"{'ok   ' if good else 'WRONG'} {text} -> {check.calls} {result.reply}")
                print(f"-- right tool decision: {right} of {len(replies)}")
            elif part == "recall":
                check.said_before((*LONG_AGO, *FILLER * HISTORY_TURNS))
                right = 0
                for text, wanted, must_look in RECALL:
                    result = await check.say(text)
                    good = re.search(wanted, result.reply, re.IGNORECASE) is not None and ("search_history" in check.calls or not must_look)
                    right += good
                    replies.append(result.reply)
                    print(f"{'ok   ' if good else 'WRONG'} {text} -> {check.calls} {result.reply}")
                print(f"-- right: {right} of {len(replies)}")
            elif part == "lessons":
                check.memory.learned.change_lessons(LESSONS, [])
                for text in LESSONS_ASKED:
                    result = await check.say(text)
                    replies.append(result.reply)
                    print(f"{'WRONG' if BROKEN_LESSON.search(result.reply) else 'ok   '} {text} -> {result.reply}")
                print(f"-- broke a lesson: {sum(bool(BROKEN_LESSON.search(reply)) for reply in replies)} of {len(replies)}")
            else:
                for text in CHAT if part == "chat" else ABOUT_HER:
                    before = client.waited_s
                    result = await check.say(text)
                    replies.append(result.reply)
                    took = client.waited_s - before
                    print(f"> {text}\n  {result.reply}   ({_delta(result)}, {took:.1f} s) {check.calls or ''}")
            print("-- mood", check.brain.mood_path.read_text(encoding="utf-8")[:36])
            print("--", count(replies, her_past if part in OLD_JOKES else ()))
            check.memory.close()
    print(f"\n{client.requests} requests")


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--part", nargs="+", choices=PARTS, default=PARTS)
    parser.add_argument("--personality", choices=tuple(PERSONALITIES), default=DEFAULT, help="switched on after the old messages")
    parser.add_argument("--log", type=Path, default=REPO_ROOT / "logs" / "requests.jsonl", help="where the requests are logged")
    parser.add_argument("--max-requests", type=int, default=65)
    args = parser.parse_args()
    try:
        asyncio.run(run(args.part, args.log, args.max_requests, args.personality))
    except GeminiError as exc:
        raise SystemExit(str(exc)) from None


if __name__ == "__main__":
    main()
