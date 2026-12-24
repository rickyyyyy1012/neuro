"""``/mood``, ``/note`` and the file behind the notes, offline."""

from __future__ import annotations

from pathlib import Path
import types
from typing import Any

import pytest

from core.config import AppConfig, PathsSection
from core.features import persona_notes
from core.features.persona_notes import MAX_NOTES, NOTE_MAX_CHARS, NoteError, add_note, load_notes, notes_block, read_notes

pytest.importorskip("discord")

from discord_bot.client import NeuroBot  # noqa: E402
from discord_bot.messages import SERVICE_DOWN  # noqa: E402
from discord_bot.config import DiscordConfig  # noqa: E402
from discord_bot.features import misc_cmds as feature  # noqa: E402
from discord_bot.service_client import ServiceUnavailable  # noqa: E402

CHANNEL_ID, OWNER, GUEST = 42, 7, 8


class Service:
    def __init__(self, status: Any = None) -> None:
        self.status, self.paths = status, []

    async def get_json(self, path: str) -> Any:
        self.paths.append(path)
        if isinstance(self.status, Exception):
            raise self.status
        return self.status


class Interaction:
    def __init__(self, user_id: int, channel_id: int) -> None:
        self.user, self.channel_id = types.SimpleNamespace(id=user_id), channel_id
        self.answers: list[str] = []
        self.response = types.SimpleNamespace(send_message=self._answer, defer=self._defer)
        self.followup = types.SimpleNamespace(send=self._answer)
        self.extras: dict[str, Any] = {}

    async def _answer(self, text: str, **_kw: Any) -> None:
        self.answers.append(text)

    async def _defer(self, **_kw: Any) -> None: ...


class Commands:
    def __init__(self, memory_dir: Path, service: Service | None = None, owner: int = OWNER) -> None:
        config = DiscordConfig(guild_id=1, chat_channel_id=CHANNEL_ID, owner_user_id=owner)
        self.bot = NeuroBot(config, service or Service())  # type: ignore[arg-type]
        feature.setup(self.bot, lambda: AppConfig(paths=PathsSection(memory_dir=str(memory_dir))))

    async def __call__(self, name: str, *args: Any, user: int = OWNER, channel: int = CHANNEL_ID) -> str:
        first, *rest = name.split()
        command: Any = self.bot.tree.get_command(first)
        for part in rest:
            command = command.get_command(part)
        interaction = Interaction(user, channel)
        await command.callback(interaction, *args)
        answer, = interaction.answers
        return answer


@pytest.fixture
def notes_file(tmp_path: Path) -> Path:
    return tmp_path / persona_notes.NOTES_NAME


# ------------------------------------------------------------------ /mood


async def test_mood(tmp_path: Path) -> None:
    service = Service({"mood": {"energy": 0.6234, "mischief": 0.35, "updated_at": "2026-01-02T03:04:05+00:00"}})
    commands = Commands(tmp_path, service)
    assert await commands("mood", user=GUEST) == "mood: energy 0.62 · mischief 0.35 (last changed <t:1767323045:R>)"
    assert service.paths == ["/status"]
    assert await commands("mood", channel=43) == "Use this in the companion channel."
    service.status = ServiceUnavailable("down")
    assert await commands("mood") == SERVICE_DOWN


@pytest.mark.parametrize(("status", "answer"), [
    ({"mood": {"energy": 0.5, "mischief": 1}}, "mood: energy 0.50 · mischief 1.00"),
    ({"mood": {"mischief": 0.2, "updated_at": "yesterday"}}, "mood: mischief 0.20"),
    ({"mood": {"energy": 0.5, "mischief": None, "updated_at": 5}}, "mood: energy 0.50"),
    ({"mood": {"energy": float("nan")}}, feature.NO_MOOD),
    ({"mood": {}}, feature.NO_MOOD), ({"mood": "fine"}, feature.NO_MOOD), ({}, feature.NO_MOOD), (None, feature.NO_MOOD),
])
def test_mood_with_missing_or_odd_fields(status: Any, answer: str) -> None:
    assert feature.mood_text(status) == answer


# ------------------------------------------------------------------ /note


async def test_add_and_list(tmp_path: Path, notes_file: Path) -> None:
    commands = Commands(tmp_path)
    assert await commands("note list") == feature.NO_NOTES and not notes_file.exists()
    assert await commands("note add", "  be\nnicer é ") == "Noted (1 of 40)."
    assert await commands("note add", "- no puns") == "Noted (2 of 40)."
    assert notes_file.read_text(encoding="utf-8") == "- be nicer é\n- - no puns\n"
    assert await commands("note list") == "1. be nicer é\n2. - no puns"


async def test_remove(tmp_path: Path, notes_file: Path) -> None:
    commands = Commands(tmp_path)
    assert "no note 1" in await commands("note remove", 1) and not notes_file.exists()
    for note in ("one", "two", "three"):
        add_note(tmp_path, note)
    for number in (0, -1, 4):
        assert f"no note {number}." in await commands("note remove", number)
    assert read_notes(tmp_path) == ["one", "two", "three"]
    assert await commands("note remove", 2) == "Removed: two (2 left)"
    assert await commands("note list") == "1. one\n2. three"
    assert await commands("note remove", 2) == "Removed: three (1 left)"
    assert await commands("note remove", 1) == "Removed: one (0 left)"
    assert await commands("note list") == feature.NO_NOTES and notes_block(tmp_path) == ""


async def test_only_the_owner(tmp_path: Path, notes_file: Path) -> None:
    add_note(tmp_path, "secret")
    commands, nobody = Commands(tmp_path), Commands(tmp_path, owner=0)
    for name, args in (("note add", ("x",)), ("note list", ()), ("note remove", (1,))):
        assert await commands(name, *args, user=GUEST) == feature.OWNER_ONLY
        assert await nobody(name, *args, user=0) == feature.NO_OWNER
    assert read_notes(tmp_path) == ["secret"]


async def test_refused_notes(tmp_path: Path, notes_file: Path) -> None:
    commands = Commands(tmp_path)
    assert "200 characters at most" in await commands("note add", "x" * (NOTE_MAX_CHARS + 1))
    assert await commands("note add", " \n ") == "What should I note?"
    assert not notes_file.exists()


async def test_the_oldest_makes_room_and_the_list_fits_in_one_message(tmp_path: Path) -> None:
    commands = Commands(tmp_path)
    for n in range(MAX_NOTES):
        add_note(tmp_path, f"{n} ".ljust(NOTE_MAX_CHARS, "x"))
    assert await commands("note add", "newest") == "Noted (40 of 40). The oldest note made room for it."
    notes = read_notes(tmp_path)
    assert len(notes) == MAX_NOTES and notes[0].startswith("1 x") and notes[-1] == "newest"
    listed = await commands("note list")
    assert len(listed) <= 2000 and len(listed.splitlines()) == MAX_NOTES and listed.endswith("\n40. newest")


async def test_an_unreadable_file_is_left_alone(tmp_path: Path, notes_file: Path) -> None:
    notes_file.write_bytes(b"- ok\n\xff\xfe\n")
    commands = Commands(tmp_path)
    assert "did not add the note" in await commands("note add", "x")
    assert "did not remove the note" in await commands("note remove", 1)
    assert await commands("note list") == feature.UNREADABLE
    assert notes_file.read_bytes() == b"- ok\n\xff\xfe\n"
    assert read_notes(tmp_path) == [] and notes_block(tmp_path) == ""
    notes_file.unlink()
    notes_file.mkdir()  # opening it raises an OSError on every system
    with pytest.raises(NoteError):
        add_note(tmp_path, "x", sleep=lambda _s: None)
    assert read_notes(tmp_path) == []


def test_the_block_and_a_file_edited_by_hand(tmp_path: Path, notes_file: Path) -> None:
    assert notes_block(tmp_path / "nowhere") == ""
    notes_file.write_text("\ufeff- one\r\n\r\n-\r\n  two  \r\n- " + "x" * 300, encoding="utf-8")
    assert load_notes(tmp_path) == ["one", "two", "x" * 300]
    assert notes_block(tmp_path) == "- one\n- two\n- " + "x" * NOTE_MAX_CHARS


@pytest.mark.parametrize(("failures", "saved"), [(persona_notes.FILE_ATTEMPTS - 1, True), (persona_notes.FILE_ATTEMPTS, False)])
async def test_a_file_in_use_is_tried_again(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, failures: int, saved: bool
) -> None:
    add_note(tmp_path, "old")
    left, real = [failures], persona_notes.os.replace

    def replace(source: Any, target: Any) -> None:
        if left[0]:
            left[0] -= 1
            raise PermissionError("in use")
        real(source, target)

    monkeypatch.setattr(persona_notes.os, "replace", replace)
    monkeypatch.setattr(persona_notes, "FILE_RETRY_S", 0)
    commands = Commands(tmp_path)
    answer = await commands("note add", "new")
    assert answer == ("Noted (2 of 40)." if saved else feature.NOT_SAVED)
    assert read_notes(tmp_path) == (["old", "new"] if saved else ["old"])
    left[0] = failures
    answer = await commands("note remove", 1)
    assert answer == ("Removed: old (1 left)" if saved else feature.NOT_REMOVED)
    assert read_notes(tmp_path) == (["new"] if saved else ["old"])
