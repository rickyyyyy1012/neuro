"""Manual one-shot live check for GeminiProvider.

Not a pytest test. Run manually only when you are ready to spend 1 API request:
    python scripts/live_check.py

It runs once a day. Its request is logged with a source of its own, so that what Neuro asked that day does not count as this check.
"""

from __future__ import annotations

import asyncio
from pathlib import Path
import sys
import time
from typing import Any

REPO_ROOT = Path(__file__).resolve().parent.parent
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from core.config import load_config
from core.telemetry import DEFAULT_REQUESTS_LOG, count_by_source, requests_today
from providers.gemini import GeminiProvider

SOURCE = "live_check"


class CheckedProvider(GeminiProvider):
    def _log(self, *args: Any, **details: Any) -> None:
        super()._log(*args, **{**details, "source": SOURCE})


async def run_live_check() -> int:
    config = load_config(REPO_ROOT / "config.toml")
    if config.app.provider.strip().lower() != "gemini":
        print(
            f"Refusing to run: [app] provider in config.toml is {config.app.provider!r}, "
            "expected 'gemini'."
        )
        return 1

    log_path = REPO_ROOT / (config.paths.requests_log or DEFAULT_REQUESTS_LOG)
    before_count = requests_today(path=log_path)
    if count_by_source(path=log_path).get(SOURCE):
        print("live_check already ran today; refusing to spend another request")
        return 0

    provider = CheckedProvider(config=config, log_path=log_path)
    prompt = "Reply with the single word: ready"
    print(f"Requests today (before): {before_count}")
    print(f"Model: {config.model.default}  |  thinking_level: {config.model.thinking_level}")
    print("Streaming response: ", end="", flush=True)

    start = time.perf_counter()
    chunks: list[str] = []
    async for chunk in provider.stream_chat(
        messages=[{"role": "user", "content": prompt}],
        system=config.personality.system_prompt,
    ):
        chunks.append(chunk)
        print(chunk, end="", flush=True)

    latency_ms = (time.perf_counter() - start) * 1000.0
    after_count = requests_today(path=log_path)
    print()
    print(f"Latency: {latency_ms:.1f} ms")
    print(f"Requests today (after): {after_count}")
    print("LIVE_CHECK_OK")
    return 0


def main() -> None:
    raise SystemExit(asyncio.run(run_live_check()))


if __name__ == "__main__":
    main()
