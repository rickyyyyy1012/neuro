"""Headless Textual smoke test for ChatApp."""

from __future__ import annotations

from unittest.mock import patch

from textual.widgets import RichLog, Static

from providers.fake import FakeProvider
from ui.chat import ChatApp


async def test_chat_app_streams_response_and_updates_counter() -> None:
    expected_chunks = ["Hello ", "from ", "fake!"]
    provider = FakeProvider(chunks=expected_chunks, chunk_delay_seconds=0.0)
    app = ChatApp(provider=provider, system_prompt="You are helpful.")

    with patch("ui.chat.today_ok_count", side_effect=[0, 1]) as mock_count:
        async with app.run_test() as pilot:
            await pilot.pause()
            counter = app.query_one("#request-counter", Static)
            assert "Requests today: 0 / 500" in str(counter.render())

            await pilot.click("#chat-input")
            await pilot.press(*"Hi there")
            await pilot.press("enter")

            # Wait for the exclusive streaming worker to finish.
            await app.workers.wait_for_complete()
            await pilot.pause()

            log = app.query_one("#chat-pane", RichLog)
            rendered_text = "\n".join(line.text for line in log.lines)

            assert "Hi there" in rendered_text
            assert "Hello from fake!" in rendered_text
            assert app.request_count == 1
            assert "Requests today: 1 / 500" in str(counter.render())
            assert "Memory: off" in str(app.query_one("#memory-status", Static).render())
            assert not app.is_streaming
            assert mock_count.call_count == 2


async def test_chat_app_memory_round_trip(tmp_path) -> None:
    from core.config import AppConfig, MemorySection, ModelSection
    from core.memory import MemoryStore

    config = AppConfig(
        model=ModelSection(max_prompt_tokens=15000),
        memory=MemorySection(
            enabled=True,
            recent_buffer_size=20,
            summarize_every_n_turns=15,
            retrieval_top_k=5,
            embedding_model="all-MiniLM-L6-v2",
        ),
    )
    store = MemoryStore(config, embedder=lambda _t: [1.0, 0.0, 0.0, 0.0], embedding_dim=4, base_dir=tmp_path)
    provider = FakeProvider(chunks=["Got it, ", "saved!"], chunk_delay_seconds=0.0)
    app = ChatApp(provider=provider, system_prompt="Be concise.", memory=store)

    try:
        with patch("ui.chat.today_ok_count", return_value=0):
            async with app.run_test() as pilot:
                await pilot.pause()
                assert "Memory: on" in str(app.query_one("#memory-status", Static).render())

                await pilot.click("#chat-input")
                await pilot.press(*"My favorite drink is espresso")
                await pilot.press("enter")
                await app.workers.wait_for_complete()
                await pilot.pause()

        assert store.turn_count() == 2
        ctx = store.get_context("What is my favorite drink?", system_prompt="Be concise.")
        # Because the turn is still in the recent buffer, it must NOT be duplicated in retrieved.
        assert ctx.retrieved == []
        recent_texts = " ".join(turn["content"] for turn in ctx.context_turns)
        assert "espresso" in recent_texts
    finally:
        store.close()
