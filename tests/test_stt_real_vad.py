"""The real RealtimeSTT recorder, VAD and Whisper must react to speech after the warm-up.

Needs ``stt/.venv`` and the cached model (skipped otherwise); no mic, no network. Set
``NEURO_STT_PYTHON`` to use a venv elsewhere, e.g. from a git worktree."""

from __future__ import annotations

import json
import os
from pathlib import Path
import subprocess

import pytest

ROOT = Path(__file__).resolve().parent.parent
PYTHON = Path(os.environ.get("NEURO_STT_PYTHON") or ROOT / "stt" / ".venv" / "Scripts" / "python.exe")
HF_HOME = Path(os.environ.get("HF_HOME") or Path.home() / ".cache" / "huggingface")
MODEL = HF_HOME / "hub" / "models--Systran--faster-whisper-base.en"


@pytest.mark.skipif(not PYTHON.exists() or not MODEL.exists(), reason="no STT venv or cached model")
def test_real_vad_fires_after_warm_up(tmp_path: Path) -> None:
    out, err = tmp_path / "out.txt", tmp_path / "err.txt"
    # Files, not pipes: a leftover worker process holding a pipe would hang the test.
    with out.open("wb") as o, err.open("wb") as e:
        code = subprocess.run(
            [str(PYTHON), str(ROOT / "tests" / "stt_vad_driver.py"), "8"],  # 8 = loud, clipped speech
            stdin=subprocess.DEVNULL, stdout=o, stderr=e, timeout=60, check=False,
        ).returncode
    log = err.read_text(encoding="utf-8", errors="replace")
    events = [json.loads(line) for line in out.read_text(encoding="utf-8").splitlines() if line.startswith("{")]
    assert code == 0, log
    assert [e["type"] for e in events] == ["ready", "speech_start", "speech_end", "transcript"], log
    assert events[-1]["text"], log
    for line in ("warming up model...", "ready in ", "speech_start", "speech_end", "transcript: "):
        assert f"stt: {line}" in log
