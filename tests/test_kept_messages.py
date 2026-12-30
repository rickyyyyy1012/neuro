"""What the brain keeps of a turn that failed is still there after a restart of the service: it is in a small file. No network."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
import json
import os
from pathlib import Path
from typing import Any

import pytest

from core.brain import IMAGE_MARK, MAX_UNANSWERED, CompanionBrain
from core.config import AppConfig
from core.history import ChatHistory
from providers.gemini import GeminiBlockedError, GeminiError

START = datetime(2026, 12, 28, 12, 0, tzinfo=timezone.utc)
FILE_NAME = "unanswered.json"
SECRET = "the code of the safe is 4471"  # must come out nowhere but in the prompt and the chat
SAM = {"id": 42, "name": "Sam", "is_owner": False}


class Memory:
    enabled = True

    def __init__(self) -> None:
        self.searched: list[tuple[str, str, list[str]]] = []

    def read_summary(self) -> str:
        return ""

    def retrieve(self, query: str, *, speaker_id: str, context: Any = ()) -> list[dict[str, Any]]:
        self.searched.append((speaker_id, query, list(context)))
        return []


class Model:
    def __init__(self) -> None:
        self.error: Exception | None = None
        self.contents: list[list[dict[str, Any]]] = []

    async def generate_json(self, system: str, contents: Any, schema: Any, image: Any = None, *, source: str = "chat") -> dict[str, Any]:
        self.contents.append(contents)
        if self.error:
            raise self.error
        return {"reply": "Fine."}


class World:
    def __init__(self, folder: Path) -> None:
        self.folder, self.now = folder, START
        self.memory, self.model = Memory(), Model()
        self.file = folder / "memory" / FILE_NAME
        self.restart()

    def restart(self) -> None:
        """A new brain on the same folders, as after a restart of the service: only the files are left."""
        self.history = ChatHistory(self.folder / "history", clock=lambda: self.now)
        self.brain = CompanionBrain(
            AppConfig(), self.model, self.history, self.memory, mood_path=self.folder / "memory" / "mood.json", schema=object(),
            clock=lambda: self.now)
        self.chat_id = self.brain.companion_chat_id()

    async def say(self, text: str, **more: Any) -> str:
        self.now += timedelta(minutes=1)
        self.model.error = None
        return (await self.brain.companion_turn(text, input_source="discord", **more)).reply

    async def fails(self, text: str, error: Exception | None = None, **more: Any) -> None:
        self.now += timedelta(minutes=1)
        self.model.error = error or GeminiError("no")
        with pytest.raises(type(self.model.error)):
            await self.brain.companion_turn(text, input_source="discord", **more)

    def prompt(self) -> list[str]:
        """The texts of the last request, the message that is asked last."""
        return [part["text"] for content in self.model.contents[-1] for part in content["parts"] if "text" in part]

    def chat(self) -> list[str]:
        return [message["content"] for message in self.history.load_messages(self.chat_id)]

    def in_file(self) -> dict[str, Any]:
        return json.loads(self.file.read_text(encoding="utf-8")) if self.file.exists() else {}

    def put_in_file(self, kept: Any) -> None:
        self.file.parent.mkdir(parents=True, exist_ok=True)
        self.file.write_text(kept if isinstance(kept, str) else json.dumps(kept), encoding="utf-8")


def entry(text: str, at: datetime, **other: Any) -> dict[str, Any]:
    return {"role": "user", "content": text, "ts": at.isoformat(), "image": False, "of": "owner", "own": text, **other}


@pytest.fixture
def world(tmp_path: Path) -> World:
    return World(tmp_path)


@pytest.fixture
def in_use(monkeypatch: pytest.MonkeyPatch) -> list[bool]:
    """While its first item is true the file cannot be replaced, as on Windows when another program has it open."""
    locked, real = [True], os.replace

    def replace(source: Any, target: Any) -> None:
        if locked[0] and Path(target).name == FILE_NAME:
            raise PermissionError(13, SECRET)  # an error can quote what it was about
        real(source, target)

    monkeypatch.setattr(os, "replace", replace)
    return locked


# ------------------------------------------------------------ after a restart


async def test_a_new_brain_has_what_the_old_one_kept(world: World) -> None:
    await world.fails("my flight is at seven")
    world.restart()
    assert await world.say("hello??") == "Fine."
    assert world.prompt()[-2:] == ["my flight is at seven", "hello??"]
    assert world.chat() == ["my flight is at seven", "hello??", "Fine."]
    assert world.in_file() == {}
    world.restart()  # and it does not come back a second time
    await world.say("thanks")
    assert world.chat() == ["my flight is at seven", "hello??", "Fine.", "thanks", "Fine."]


async def test_all_of_them_are_there_in_their_order(world: World) -> None:
    for number in range(MAX_UNANSWERED + 1):
        await world.fails(f"message {number}")
        world.restart()
    await world.say("hello??")
    assert world.chat() == [*(f"message {number}" for number in range(1, MAX_UNANSWERED + 1)), "hello??", "Fine."]


async def test_a_message_that_is_sent_again_is_there_once(world: World) -> None:
    """Shows what must stay so: the message that is sent again takes the place of its first try, also of one that the file brought back."""
    await world.fails("are you there?")
    world.restart()
    await world.say("are you there?")
    assert world.chat() == ["are you there?", "Fine."]


async def test_it_is_still_a_guests_message(world: World) -> None:
    await world.fails("which game was it?", speaker=SAM)
    world.restart()
    await world.say("hello??", speaker=SAM)
    assert world.memory.searched[-1] == ("42", "hello??", ["which game was it?"])  # in Sam's memories, as the context of the question
    world.restart()
    await world.fails("and mine?")
    world.restart()
    await world.say("hello??", speaker=SAM)
    assert world.prompt()[-2:] == ["and mine?", "hello??"]
    assert "and mine?" not in world.memory.searched[-1][2]  # the owner's is in the prompt, but Sam's memories are not searched for it


async def test_a_picture_is_kept_as_its_mark_only(world: World) -> None:
    await world.fails("what is this?", image=(b"\x89PNG", "image/png"))
    assert "PNG" not in json.dumps(world.in_file())
    world.restart()
    await world.say("hello??")
    assert world.prompt()[-2:] == [f"{IMAGE_MARK} what is this?", "hello??"]
    assert [bool(message.get("image")) for message in world.history.load_entries(world.chat_id)] == [True, False, False]


async def test_a_hopeless_error_drops_it_from_the_file_too(world: World) -> None:
    await world.fails("first")
    world.restart()
    await world.fails("second", GeminiBlockedError("blocked"))
    assert world.prompt()[-2:] == ["first", "second"]  # it was there, and may be what the model refused
    assert world.in_file() == {}
    world.restart()
    await world.say("third")
    assert world.chat() == ["third", "Fine."]


async def test_a_running_service_has_no_time_limit(world: World) -> None:
    """This worked before, and must stay: only what is read from the file can be too old."""
    await world.fails("before the weekend")
    world.now += timedelta(days=3)
    await world.say("hello??")
    assert world.chat() == ["before the weekend", "hello??", "Fine."]


# ------------------------------------------------------------ what the file may bring back


@pytest.mark.parametrize("bad, warned", [
    (entry(SECRET, START - timedelta(hours=25)), False),  # from yesterday, or from a backup that was restored
    (entry(SECRET, START + timedelta(hours=25)), False),
    (entry(SECRET, START, of="../owner"), True),
    (entry(SECRET, START, of="guest"), True),
    (entry(SECRET, START, of=42), True),
    (entry(SECRET, START, content=[SECRET]), True),
    (entry("  ", START, own=SECRET), True),
    (entry(SECRET, START, ts="yesterday"), True),
    (entry(SECRET, START, ts=None), True),
    (entry(SECRET, START, image=SECRET), True),
    (entry(SECRET, START, own=None), True),
    ({"content": SECRET}, True),
    (SECRET, True),
])
async def test_an_entry_that_is_old_or_makes_no_sense_is_left_out(
    world: World, capsys: pytest.CaptureFixture[str], bad: Any, warned: bool,
) -> None:
    world.put_in_file({world.chat_id: [bad, entry("still waiting", START - timedelta(hours=23))]})
    world.restart()
    printed = capsys.readouterr()
    assert (printed.err.count("brain warning") == 1 and FILE_NAME in printed.err) if warned else not printed.err
    await world.say("hello??")
    assert world.chat() == ["still waiting", "hello??", "Fine."]
    assert SECRET not in "\n".join(world.prompt()) and world.in_file() == {}
    printed = capsys.readouterr()
    assert SECRET not in printed.out + printed.err and "warning" not in printed.err


async def test_a_chat_that_is_gone_brings_nothing_back(world: World, capsys: pytest.CaptureFixture[str]) -> None:
    waiting = entry("still waiting", START)
    too_long = "2026-12-01-0900-" + "1" * 5000  # looks like a chat's id, but no file can have that name
    world.put_in_file({"2026-12-01-0900": [entry(SECRET, START)], "../../x": [entry(SECRET, START)],
                       too_long: [entry(SECRET, START)], world.chat_id: [waiting]})
    world.restart()
    assert world.brain._unanswered == {world.chat_id: [waiting]}  # noqa: SLF001
    await world.say("hello??")
    assert world.chat() == ["still waiting", "hello??", "Fine."] and world.in_file() == {}
    assert capsys.readouterr().err == ""


@pytest.mark.parametrize("damaged", [
    '{"' + SECRET,
    json.dumps([entry(SECRET, START)]),
    json.dumps({"chats": SECRET}),
    json.dumps(SECRET),
    "[" * 100_000,
    "",
])
async def test_a_damaged_file_is_nothing(world: World, capsys: pytest.CaptureFixture[str], damaged: str) -> None:
    world.put_in_file(damaged)
    world.restart()
    printed = capsys.readouterr()
    assert printed.err.count("brain warning") == 1 and FILE_NAME in printed.err
    assert SECRET not in printed.out + printed.err
    await world.say("hello??")
    assert world.chat() == ["hello??", "Fine."] and world.in_file() == {}  # the next change wrote it anew


async def test_a_file_that_is_no_text_is_nothing(world: World, capsys: pytest.CaptureFixture[str]) -> None:
    world.put_in_file({})
    world.file.write_bytes(b"\xff\xfe\x00{")
    world.restart()
    assert "(UnicodeDecodeError)" in capsys.readouterr().err
    assert await world.say("hello??") == "Fine."


async def test_only_the_newest_come_out_of_a_long_file(world: World) -> None:
    world.put_in_file({world.chat_id: [entry(f"message {number}", START) for number in range(MAX_UNANSWERED + 3)]})
    world.restart()
    await world.say("hello??")
    assert world.chat() == [*(f"message {number}" for number in range(3, MAX_UNANSWERED + 3)), "hello??", "Fine."]


async def test_creating_a_brain_writes_nothing(world: World, tmp_path: Path) -> None:
    """Shows what must stay so: a brain that is only created (a script, a test) changes no file, whatever it finds."""
    assert not world.file.parent.exists()
    old = json.dumps({world.chat_id: [entry("long ago", START - timedelta(days=9)), "nonsense"]})
    world.put_in_file(old)
    world.restart()
    assert world.file.read_text(encoding="utf-8") == old and [path.name for path in world.file.parent.iterdir()] == [FILE_NAME]


async def test_a_turn_with_nothing_to_keep_writes_no_file(world: World) -> None:
    """This too must stay so: without a failed turn there is no file."""
    await world.say("hi")
    await world.fails("refused", GeminiBlockedError("blocked"))
    assert not world.file.exists()


# ------------------------------------------------------------ a file that cannot be read


@pytest.fixture
def unreadable(monkeypatch: pytest.MonkeyPatch) -> list[bool]:
    """While its first item is true the file cannot be opened, as on Windows when another program has it open."""
    locked, real = [True], Path.read_text

    def read_text(path: Path, *args: Any, **kwargs: Any) -> str:
        if locked[0] and path.name == FILE_NAME:
            raise PermissionError(13, SECRET)
        return real(path, *args, **kwargs)

    monkeypatch.setattr(Path, "read_text", read_text)
    return locked


async def test_a_file_that_is_in_use_at_the_start_is_read_by_the_next_turn(
    world: World, unreadable: list[bool], capsys: pytest.CaptureFixture[str],
) -> None:
    unreadable[0] = False
    await world.fails("my flight is at seven")
    unreadable[0] = True
    world.restart()
    printed = capsys.readouterr()
    assert "could not read unanswered.json (PermissionError)" in printed.err and SECRET not in printed.out + printed.err
    unreadable[0] = False
    assert await world.say("hello??") == "Fine."
    assert world.prompt()[-2:] == ["my flight is at seven", "hello??"]
    assert world.chat() == ["my flight is at seven", "hello??", "Fine."] and world.in_file() == {}


async def test_nothing_is_written_over_a_file_that_was_not_read_yet(world: World, unreadable: list[bool]) -> None:
    unreadable[0] = False
    await world.fails("my flight is at seven")
    before = world.file.read_bytes()
    unreadable[0] = True
    world.restart()
    assert await world.say("hello??") == "Fine."  # answered without it: nobody could read it
    await world.fails("are you there")
    assert world.file.read_bytes() == before  # neither the answer nor the failure has cost what the file has
    unreadable[0] = False
    await world.say("well?")
    assert world.prompt()[-3:] == ["my flight is at seven", "are you there", "well?"]
    assert world.chat() == ["hello??", "Fine.", "my flight is at seven", "are you there", "well?", "Fine."]
    assert world.in_file() == {}
    world.restart()  # and none of it comes back
    await world.say("thanks")
    assert world.chat()[-2:] == ["thanks", "Fine."] and world.chat().count("my flight is at seven") == 1


async def test_what_was_kept_since_is_written_as_soon_as_the_file_is_read(world: World, unreadable: list[bool]) -> None:
    unreadable[0] = False
    await world.fails("my flight is at seven")
    unreadable[0] = True
    world.restart()
    await world.fails("are you there")
    unreadable[0], world.model.error = False, None
    await world.brain.proactive_turn("say something")  # a turn that nobody asked for reads it, and writes what both have
    assert [kept["content"] for kept in world.in_file()[world.chat_id]] == ["my flight is at seven", "are you there"]
    world.restart()
    await world.say("well?")
    assert world.prompt()[-3:] == ["my flight is at seven", "are you there", "well?"]


@pytest.mark.parametrize("answered", [True, False])
async def test_a_message_that_was_sent_again_before_the_file_was_read_is_there_once(
    world: World, unreadable: list[bool], answered: bool,
) -> None:
    unreadable[0] = False
    await world.fails("are you there?")
    unreadable[0] = True
    world.restart()
    await (world.say if answered else world.fails)("are you there?")  # no answer came, so the user asks once more
    unreadable[0] = False
    await world.say("thanks")
    assert world.chat().count("are you there?") == 1 and world.prompt().count("are you there?") == 1
    assert world.in_file() == {}


async def test_only_the_newest_are_left_of_what_the_file_and_the_brain_have(world: World, unreadable: list[bool]) -> None:
    unreadable[0] = False
    for number in range(MAX_UNANSWERED):
        await world.fails(f"old {number}")
    unreadable[0] = True
    world.restart()
    await world.fails("new 0")
    await world.fails("new 1")
    unreadable[0] = False
    await world.say("well?")
    assert world.chat() == [*(f"old {number}" for number in range(2, MAX_UNANSWERED)), "new 0", "new 1", "well?", "Fine."]


# ------------------------------------------------------------ a file that cannot be written


async def test_a_file_in_use_costs_a_warning_and_not_the_turns_own_error(
    world: World, in_use: list[bool], capsys: pytest.CaptureFixture[str],
) -> None:
    await world.fails(SECRET)  # the model's error, not the file's
    printed = capsys.readouterr()
    assert printed.err.count("brain warning") == 1 and "(PermissionError)" in printed.err
    assert SECRET not in printed.out + printed.err
    assert not list(world.file.parent.glob("*.tmp"))  # nothing with the message in it is left lying
    await world.say("hello??")  # the brain itself still has it
    assert world.chat() == [SECRET, "hello??", "Fine."]


async def test_a_file_in_use_does_not_cost_the_reply_and_the_next_turn_writes_it(
    world: World, in_use: list[bool], capsys: pytest.CaptureFixture[str],
) -> None:
    in_use[0] = False
    await world.fails("first")
    in_use[0] = True
    assert await world.say("hello??") == "Fine."
    assert "(PermissionError)" in capsys.readouterr().err and world.in_file() != {}  # the file still has what is answered now
    in_use[0] = False
    await world.say("more")
    assert world.in_file() == {} and capsys.readouterr().err == ""
    world.restart()
    await world.say("last")
    assert world.chat().count("first") == 1



async def test_an_answered_message_does_not_come_back_although_the_file_still_has_it(world: World, in_use: list[bool]) -> None:
    in_use[0] = False
    await world.fails("first")
    in_use[0] = True
    await world.say("hello??")  # answered, but the file could not be told
    assert world.in_file() != {}
    in_use[0] = False
    world.restart()  # before another turn has written it
    await world.say("more")
    assert world.chat() == ["first", "hello??", "Fine.", "more", "Fine."] and world.prompt().count("first") == 1
    assert world.in_file() == {}


async def test_a_temporary_file_that_could_not_be_removed_is_removed_by_the_next_turn(
    world: World, in_use: list[bool], monkeypatch: pytest.MonkeyPatch,
) -> None:
    stuck, real = [True], Path.unlink

    def unlink(path: Path, *args: Any, **kwargs: Any) -> None:
        if stuck[0] and path.name == FILE_NAME + ".tmp":
            raise PermissionError(13, SECRET)
        real(path, *args, **kwargs)

    monkeypatch.setattr(Path, "unlink", unlink)
    await world.fails(SECRET)
    assert [path.name for path in world.file.parent.glob("*.tmp")] == [FILE_NAME + ".tmp"]
    stuck[0] = False
    await world.say("hello??")  # the brain still has it, and the file never had: nothing is left to write
    assert world.chat() == [SECRET, "hello??", "Fine."] and not list(world.file.parent.glob("*.tmp"))
