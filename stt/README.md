# STT sidecar

Local, offline speech-to-text for the companion orb. It runs in its **own Python 3.12
venv** (`stt/.venv`) because RealtimeSTT / faster-whisper / ONNX do not target the main
app's Python 3.15. Never install these packages into the main environment.

- Engine: RealtimeSTT + faster-whisper, CPU, `int8`, model from `[stt] model` (`base.en`)
- Mic: `sounddevice`, 16 kHz mono PCM16, fed with `recorder.feed_audio()`
  (`AudioToTextRecorder(use_microphone=False)`)
- No wake word: it listens continuously while the orb (F6) is open
- No cloud calls. The model is downloaded once from Hugging Face on first run, then cached.

## Setup

```powershell
powershell -ExecutionPolicy Bypass -File stt\setup.ps1
```

Then open the orb with F6. If `stt/.venv` is missing, the orb still works without voice
(the server logs `STT disabled: ...` to stderr).

Manual check (no mic, no model): `stt\.venv\Scripts\python.exe stt\stt_service.py --fake`

## Config (`config.toml`)

```toml
[stt]
enabled = true
python = "stt/.venv/Scripts/python.exe"   # relative to the repo root
model = "base.en"
language = "en"
pause_while_speaking = true               # half-duplex: mic off while the orb talks
resume_delay_ms = 350                     # mic back on this long after playback ends
silence_timeout_s = 0.6                   # silence that ends an utterance
```

## Protocol

stdout, one JSON object per line (logs go to stderr only):

| event | meaning |
| --- | --- |
| `{"type":"ready"}` | model loaded, mic open |
| `{"type":"speech_start"}` | voice activity began |
| `{"type":"speech_end"}` | utterance ended (silence) |
| `{"type":"transcript","text":"..."}` | final text; `""` = nothing usable (or cut by PAUSE) |
| `{"type":"error","error":"..."}` | e.g. `mic_unavailable:...`, `missing_dependency:...` |

stdin commands, one per line: `PAUSE`, `RESUME`, `QUIT`. stdin EOF = `QUIT`, so the sidecar
exits when the orb server dies. While paused, no mic audio reaches the recorder.
