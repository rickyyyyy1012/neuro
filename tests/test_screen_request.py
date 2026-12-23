"""When a message asks Neuro to look at the screen, and when it only mentions it."""

from __future__ import annotations

from typing import Any

import pytest

from core.config import DEFAULT_SCREEN_TRIGGER_PHRASES
from discord_bot.config import DiscordConfig
from discord_bot.screen_request import asks_for_screen

ASKS = [
    'look at my screen',
    'LOOK at my Screen please',
    'hey, what’s on my screen?',
    'what is on my screen',
    'whats on my screen rn',
    'neuro what do you see on my screen',
    'can you see my screen?',
    'can u see whats on my screen',
    'check my screen',
    'check out my monitor real quick',
    'take a look at my screen',
    'look at what is on my screen',
    'have a peek at my second monitor',
    'what am i looking at',
    'What am I watching right now?',
    'take a screenshot',
    'can you take another screenshot',
    "describe what's on the screen",
    'tell me what is on my screen',
    "see what i'm doing",
    'look at this thing on my screen',
    'can you read the text on my screen',
    'okay so look at my screen and tell me what you think',
    "I'm stuck, look at my screen",
    "don't be shy, look at my screen",
    "what do you think about what's on my screen",
    "what's on my screen?",
    'can you check the screen',
    'explain the error on my other monitor',
    'look at the top left corner of the screen',
    'what am i doing right now',
]
DOES_NOT_ASK = [
    'my screen is dirty',
    "don't look at my screen",
    'please do not look at my screen',
    'stop looking at my screen',
    'never look at my screen',
    "you can't see my screen",
    'i look at my screen all day',
    'I was looking at my screen',
    'my screen broke',
    'i need a new monitor',
    'what is the best monitor',
    'look at the weather',
    'what are you doing',
    'the movie is on the big screen',
    'i shared my screen with a friend',
    'what screen size do you have',
    'look at this',
    'what am i doing with my life',
    'I took a screenshot',
    'did you see the movie',
    'watch out',
    'what is on your mind',
    'what should i watch',
    'check out the new monitor I bought',
    'explain how this desktop app works',
    'we should watch a movie on the screen',
    'what am i doing here',
    'check out the monitor I bought',
    'look at this new monitor',
    'look at my new monitor',
    'check out my monitor stand',
    'describe how the display works',
    'how do i take a screenshot',
    'we should see a movie on the big screen',
    'did you see a movie on the screen',
    'what am i doing right now with my life',
]


@pytest.mark.parametrize("text", [*ASKS, *DEFAULT_SCREEN_TRIGGER_PHRASES])
def test_it_asks(text: str) -> None:
    assert asks_for_screen(text) and DiscordConfig().triggers_screenshot(text)


@pytest.mark.parametrize("text", DOES_NOT_ASK)
def test_it_does_not_ask(text: str) -> None:
    assert not asks_for_screen(text) and not DiscordConfig().triggers_screenshot(text)


def test_own_phrases_come_on_top_and_none_turns_it_off() -> None:
    own = DiscordConfig(screen_trigger_phrases=["peekaboo"])
    assert own.triggers_screenshot("Peekaboo!") and own.triggers_screenshot("what is on my screen")
    assert not DiscordConfig(screen_trigger_phrases=[]).triggers_screenshot("look at my screen")


async def test_a_voice_note_can_ask_too(monkeypatch: pytest.MonkeyPatch) -> None:
    pytest.importorskip("discord")
    from discord_bot import bridge_screen
    from tests.test_discord_bot import OWNER_ID, _bridge, _message

    monkeypatch.setattr(bridge_screen, "capture_primary_png", lambda: b"PNG")
    bridge, channel, service = _bridge(owner_user_id=OWNER_ID)
    message: Any = _message("", channel=channel, author_id=OWNER_ID)
    await bridge.on_message(message, said="[voice note] what is on my screen", attachments=[])
    assert service.sent[0]["image"] == (b"PNG", "image/png")
    bridge.stop_all_typing()
