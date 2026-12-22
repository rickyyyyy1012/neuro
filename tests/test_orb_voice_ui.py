"""Terminal side of voice turns: the link announces the active chat, a spoken turn shows as
"[voice] ..." followed by the reply, and terminal-typed replies render as before."""

from __future__ import annotations

import asyncio
from pathlib import Path
from unittest.mock import patch

from tests.test_orb_popout import FakeLink, FakeOrbSession, _app, _until


class VoiceLink(FakeLink):
    def __init__(self) -> None:
        super().__init__()
        self.active: list[str | None] = []

    async def set_active_chat(self, chat_id: str | None) -> bool:
        self.active.append(chat_id)
        return True


async def test_voice_transcript_and_reply_render_in_terminal(tmp_path: Path) -> None:
    link = VoiceLink()
    session = FakeOrbSession(link=link)
    app = _app(tmp_path, session)
    with patch("ui.chat.today_ok_count", return_value=0):
        async with app.run_test(size=(120, 30)) as pilot:
            await pilot.press("f6")
            await asyncio.wait_for(session.entered.wait(), 2)
            await _until(lambda: link.active)
            assert link.active == [app.chat_id]  # voice turns go to the chat on screen

            await link.queue.put({"type": "orb_state", "state": "thinking"})  # not rendered
            await link.queue.put({"type": "voice_transcript", "text": "how are you", "input_source": "voice"})
            await link.queue.put({"type": "reply", "id": "v1", "reply": "fine, you?", "request_id": None,
                                  "user_text": "how are you", "has_image": False,
                                  "input_source": "voice", "display": "both", "speak": True})
            await _until(lambda: app.transcript and app.transcript[-1].text == "fine, you?")
            texts = [(e.kind, e.text) for e in app.transcript[-2:]]
            assert texts == [("user", "[voice] how are you"), ("assistant", "fine, you?")]
            assert app.messages[-2:] == [
                {"role": "user", "content": "[voice] how are you"},
                {"role": "assistant", "content": "fine, you?"},
            ]

            # terminal-typed: display "terminal" still renders in the terminal
            await pilot.press("o", "k", "enter")
            await _until(lambda: link.sent)
            rid = link.sent[0]["request_id"]
            await link.queue.put({"type": "reply", "id": "t1", "reply": "noted", "request_id": rid,
                                  "user_text": "ok", "input_source": "terminal", "display": "terminal",
                                  "speak": True})
            await _until(lambda: not app.is_streaming)
            assert [(e.kind, e.text) for e in app.transcript[-2:]] == [("user", "ok"), ("assistant", "noted")]

            # a failed spoken turn is shown; it has no request_id of ours
            await link.queue.put({"type": "error", "error": "RuntimeError", "input_source": "voice"})
            await _until(lambda: app.transcript[-1].kind == "error")
            assert "Voice turn failed" in app.transcript[-1].text

            # a GeminiError carries a snippet of what the model sent back
            await link.queue.put({"type": "error", "error": "GeminiError", "input_source": "voice",
                                  "detail": "Gemini returned a response that is not a JSON object: {\"reply\": \"cut"})
            await _until(lambda: "cut" in app.transcript[-1].text)
            assert app.transcript[-1].text.startswith("Voice turn failed: Gemini returned a response")

            session.electron.closed.set()
            await app.workers.wait_for_complete()


async def test_link_without_set_active_chat_still_works(tmp_path: Path) -> None:
    link = FakeLink()  # older link object: no set_active_chat
    session = FakeOrbSession(link=link)
    app = _app(tmp_path, session)
    with patch("ui.chat.today_ok_count", return_value=0):
        async with app.run_test(size=(120, 30)) as pilot:
            await pilot.press("f6")
            await asyncio.wait_for(session.entered.wait(), 2)
            await pilot.pause()
            assert app._orb_link is link  # noqa: SLF001
            session.electron.closed.set()
            await app.workers.wait_for_complete()
