"""Contract tests for LLMProvider and FakeProvider."""

from __future__ import annotations

from providers.base import LLMProvider
from providers.fake import DEFAULT_CHUNKS, FakeProvider


async def test_fake_provider_implements_interface_and_streams_chunks() -> None:
    provider = FakeProvider(chunk_delay_seconds=0.0)
    assert isinstance(provider, LLMProvider)

    messages = [{"role": "user", "content": "Hello"}]
    chunks = [chunk async for chunk in provider.stream_chat(messages, system="Test system")]

    assert len(chunks) == len(DEFAULT_CHUNKS)
    assert all(isinstance(chunk, str) and chunk for chunk in chunks)
    assert "".join(chunks) == "".join(DEFAULT_CHUNKS)


async def test_fake_provider_custom_chunks() -> None:
    custom = ["one ", "two ", "three"]
    provider = FakeProvider(chunks=custom, chunk_delay_seconds=0.0)

    chunks = [chunk async for chunk in provider.stream_chat([], system="")]
    assert chunks == custom
