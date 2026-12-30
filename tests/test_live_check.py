"""``scripts/live_check.py`` runs once a day, whatever else was asked that day. With a client that asks nobody."""

from __future__ import annotations

import json
from pathlib import Path
from types import SimpleNamespace

import pytest

from core.config import AppConfig, AppSection, PathsSection
from core.telemetry import log_request
from providers.gemini import GeminiProvider
from scripts import live_check


async def test_it_counts_its_own_request_only(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]) -> None:
    log, asked = tmp_path / "requests.jsonl", []
    config = AppConfig(app=AppSection(provider="gemini"), paths=PathsSection(requests_log=str(log)))
    client = SimpleNamespace(models=SimpleNamespace(
        generate_content_stream=lambda **request: asked.append(request) or iter([SimpleNamespace(text="ready")])))
    monkeypatch.setattr(live_check, "load_config", lambda _path: config)
    monkeypatch.setattr(GeminiProvider, "_get_client", lambda _self: client)
    log_request(provider="gemini", model="m", est_input_tokens=1, latency_ms=1, ok=True, path=log)  # Neuro has answered today

    assert await live_check.run_live_check() == 0
    assert len(asked) == 1 and "LIVE_CHECK_OK" in capsys.readouterr().out
    assert json.loads(log.read_text(encoding="utf-8").splitlines()[-1])["source"] == "live_check"

    assert await live_check.run_live_check() == 0
    assert len(asked) == 1 and "already ran today" in capsys.readouterr().out
