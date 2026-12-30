"""Every address of the service needs its token, also those of features that are added later."""

from __future__ import annotations

import dataclasses
from pathlib import Path
import re
from types import SimpleNamespace

import aiohttp

from core.companion_service import CompanionService
from core.config import AppConfig
from core.fakes import FakeBrain, FakeTTS
from core.features._registry import FEATURES, FeatureContext, load_features
from core.history import ChatHistory

# On purpose: whether it runs, and the brain page without any data in it. Do not add one that says anything about the user.
PUBLIC = {"/health", "/brain", "/brain/assets/{name}"}


async def test_every_route_needs_the_token(tmp_path: Path) -> None:
    config = AppConfig()
    config = dataclasses.replace(config, paths=dataclasses.replace(
        config.paths, memory_dir=str(tmp_path / "memory"), logs_dir=str(tmp_path / "logs"), requests_log=str(tmp_path / "logs" / "r.jsonl")))
    (tmp_path / "memory").mkdir()
    history = ChatHistory(tmp_path / "history")
    features = load_features(FeatureContext(
        config, None, history, SimpleNamespace(enabled=False, connection=None), memory_dir=tmp_path / "memory",
        logs_dir=tmp_path / "logs", tts=FakeTTS(), config_path=tmp_path / "config.toml"))
    assert len(features) == len(FEATURES)  # one that was not loaded has no routes to look at
    server = CompanionService(config, FakeBrain(), FakeTTS(), history=history, features=features)
    base = f"http://127.0.0.1:{await server.start(port=0, background=False)}"
    try:
        assert server._runner is not None and server._runner.app is not None
        routes = {(route.method, route.resource.canonical) for route in server._runner.app.router.routes() if route.resource}
        assert len(routes) == len(server._runner.app.router.routes()) > 30
        let_in = set()
        async with aiohttp.ClientSession() as http:
            for method, path in sorted(routes):
                url = base + re.sub(r"\{\w+\}", "x", path)
                for wrong in ({}, {"params": {"token": "wrong"}}, {"headers": {"Authorization": "Bearer wrong"}}):
                    async with http.request(method, url, **wrong) as response:
                        if response.status != 401:
                            let_in.add(path)
        assert let_in == PUBLIC
    finally:
        await server.stop()
