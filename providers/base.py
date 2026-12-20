"""Abstract base class for all LLM providers."""

from __future__ import annotations

from abc import ABC, abstractmethod
from collections.abc import AsyncIterator, Mapping, Sequence

Message = Mapping[str, str]


class LLMProvider(ABC):
    """Interface that every model provider must implement.

    All UI code interacts exclusively with this interface and never imports
    a vendor SDK directly.
    """

    name: str = "base"

    @abstractmethod
    def stream_chat(
        self,
        messages: Sequence[Message],
        system: str,
    ) -> AsyncIterator[str]:
        """Yield incremental text chunks for the assistant response.

        Args:
            messages: Conversation history as dicts with ``role`` and ``content``.
            system: System prompt defining assistant personality and rules.

        Yields:
            Non-empty text chunks as they arrive.
        """
        raise NotImplementedError
