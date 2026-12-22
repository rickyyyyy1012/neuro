# AGENTS.md — neuro-chat

Instructions and conventions for any coding agent working in this repository.

## Project Overview

`neuro-chat` is a personal, zero-budget, terminal-based AI chatbot with a
coding-agent-style TUI (inspired by Claude Code):

- Bordered input box at the bottom
- Scrolling output pane with streaming text
- Spinner while the model is thinking / streaming
- Visible request counter
- In-app settings menu (planned milestone)

Target platform: Windows 11 with Windows Terminal (not legacy conhost), Python 3.11+.

## Stack (Do Not Change Without Approval)

- **TUI**: `textual` (built on `rich`).
- **LLM SDK**: `google-genai` (`from google import genai`), streaming via
  `client.models.generate_content_stream(model=..., contents=...)`, iterating `chunk.text`.
- **Config**: TOML read with stdlib `tomllib`, written with `tomli-w`.
- **API Key**: OS credential store via `keyring` (service name `"neuro-chat"`).
  `GEMINI_API_KEY` env var is allowed as a dev override. Never store keys in
  `config.toml`, never commit them, never hardcode them.
- **Memory (planned)**: SQLite + `sqlite-vec`, plus `memory/recent.jsonl` and
  `memory/summary.md`.
- **Embeddings (planned)**: Local `sentence-transformers` model
  `all-MiniLM-L6-v2` (zero API calls).
- **Tests**: `pytest` + `pytest-asyncio`. Test Textual apps headlessly with
  `app.run_test()`.

## Hard Constraints

1. **Provider boundary**: All model calls go through `providers/base.py`
   (`LLMProvider`). The UI (`ui/`) never imports `google-genai` or any SDK directly.
2. **Streaming required**: Every chat response must stream incrementally.
3. **No network in tests**: `FakeProvider` (`providers/fake.py`) is the default
   provider during development and testing. Tests must never make real API calls.
4. **Prompt budget**: Keep the assembled prompt under ~15,000 tokens
   (free tier ceiling is 250K TPM at 15 RPM — TPM is the real bottleneck).
5. **Telemetry**: Every real API call must log to `logs/requests.jsonl`:
   timestamp, model, estimated input tokens, latency, and success/failure.
6. **Async UI**: Use `async` throughout where the UI or streaming needs it.
   Never block the Textual event loop.
7. **Git hygiene**: Keep `.env`, `.env.*`, `logs/`, and `memory/` in `.gitignore`.
8. **Config hygiene**: Model names live in `config.toml`, never hardcoded in Python.

## Repository Layout

```
.
├── AGENTS.md              # rules for agent sessions
├── PLAN.md                # state, decisions, roadmap
├── pyproject.toml         # package metadata and dependencies
├── config.toml            # non-secret runtime configuration
├── app.py                 # entry point (`python -m app`)
├── neuro.cmd              # double-click: everything at once (runs launcher.py)
├── launcher.py            # terminal chat + hidden service and Discord bot, stopped together
├── neuro_tray.pyw         # double-click: service + Discord bot behind a tray icon, no terminal
├── neuro-tray.cmd         # the same, if .pyw files do not open with pythonw
├── providers/
│   ├── base.py            # LLMProvider ABC
│   ├── fake.py            # FakeProvider (offline streaming)
│   └── gemini.py          # Gemini provider (stream_chat + generate_json)
├── core/
│   ├── config.py          # TOML config loader/saver
│   ├── history.py         # per-chat transcripts in history/<chat_id>.jsonl
│   ├── memory.py          # SQLite + sqlite-vec memory, per speaker
│   ├── telemetry.py       # JSONL request logger (with `source`)
│   ├── quota.py           # companion daily quota guard
│   ├── mood.py            # companion mood (memory/mood.json)
│   ├── persona.py         # companion system prompt
│   ├── brain.py           # companion single-call JSON turns
│   ├── idle.py            # idle/sleep + proactive scheduler
│   ├── tts.py             # Fish Audio TTS client
│   ├── companion_service.py # always-on local service: brain, WS, TTS, history API (aiohttp)
│   ├── service_link.py    # finds/joins the running service (memory/service.json)
│   ├── process_control.py # Ctrl+Break = clean stop; single-instance claim; pid file (memory/bot.lock)
│   ├── orb_launcher.py    # OrbSession: Electron (+ server if none runs) (F6)
│   ├── stt_sidecar.py     # spawns/reads the local STT sidecar (voice)
│   └── orb_fakes.py       # FakeBrain / FakeTTS for offline checks
├── ui/
│   ├── chat.py            # ChatApp, TranscriptLog, PasteInput
│   ├── settings.py        # keyboard-only SettingsScreen modal
│   ├── history.py         # keyboard-only HistoryScreen popup (F4)
│   ├── theme.py           # themes + icon sets
│   ├── widgets.py         # transcript entries + Rich renderers
│   └── neuro.tcss         # the single stylesheet
├── discord_bot/           # Discord text bot, a client of the service (see its README.md)
├── orb/                   # Electron companion window (Node; `npm test` in orb/)
├── assets/sfx/            # orb sound effects (Phase 2)
├── stt/                   # STT sidecar: own Python 3.12 venv (stt/setup.ps1), never the main env
├── tests/                 # pytest suite (offline only)
├── memory/                # gitignored runtime data
├── history/               # gitignored chat transcripts
└── logs/                  # gitignored runtime logs
```

## Conventions

- Keep modules small, typed, and focused.
- Use `pathlib.Path` for paths (Windows-friendly).
- Prefer stdlib (`tomllib`, `dataclasses`, `abc`, `asyncio`, `json`).
- Handle optional dependencies cleanly so Milestone 1 runs without `google-genai`,
  `keyring`, `sqlite-vec`, or `sentence-transformers`.
- Message format passed to `LLMProvider.stream_chat(messages, system)`:
  a sequence of dicts `{"role": "user" | "assistant", "content": str}`.

## Running the App & Tests

- **Run everything**: double-click `neuro.cmd` (or `python launcher.py`). Ctrl+Q stops the service and the bot it
  started; ones that were already running are left alone. Logs: `logs/service.log`, `logs/discord_bot.log`.
- **Run without a terminal**: double-click `neuro_tray.pyw` (service + bot, tray icon). "Quit Neuro" stops only what
  the tray started. Log: `logs/tray.log`.
- **Run the app**: `python -m app`
- **Run the companion service** (optional, always-on): `python -m core.companion_service`. The terminal attaches
  to it at startup ("Service: attached"); without it the terminal runs locally as before.
- **Run the Discord bot**: `discord_bot\.venv\Scripts\python -m discord_bot.bot` (needs the service; setup in `discord_bot/README.md`).
  It runs in its own Python 3.12 venv: discord.py 2.7.1 + davey 0.1.7 are pinned as a pair (davey 0.2 = silent
  calls). The main environment only needs discord.py for the tests.
- **Run tests**: `python -m pytest`
- **Default test/dev provider**: `FakeProvider` (configured via `[app] provider = "fake"` in `config.toml`).
- **Keybindings**: `F6` pop out to the desktop orb (the terminal stays usable and chats through the orb server until the orb closes; F1/F4/new chat wait until then), `F1` settings modal, `F2` copy last assistant response, `F3` cycle theme (persisted), `F4` chat history popup, `Ctrl+N` / `Ctrl+L` new chat (same action; the old chat stays in history), `Ctrl+C` copy selection (does **not** quit), `Ctrl+V` / right-click paste, `Ctrl+Q` quit.
- **UI themes**: Three Textual themes in `ui/theme.py` — `midnight` (default), `mono`, `amber`; selected by `[ui] theme`, switchable with `F3` or the settings modal. Do not add more without approval. All styles live in `ui/neuro.tcss`.
- **Clipboard**: Always use `core/clipboard.py` (`pyperclip` with Textual OSC 52 / `App.clipboard` fallback). Never log clipboard contents.
- **Chat history**: `core/history.py` stores one `history/<chat_id>.jsonl` per chat (first line is a
  `{"type": "meta", ...}` record; ids are `YYYY-MM-DD-HHMM[-N]`); `history/last.json` remembers the active
  chat. Switching chats rewrites `memory/recent.jsonl` from that chat's history; `summary.md` and
  `vectors.db` stay global. Titles are never LLM-generated.
- **Quota day**: `core/telemetry.today_ok_count()` counts from midnight America/Los_Angeles (Gemini's
  reset), which needs the `tzdata` package on Windows.
- **Companion orb**: see PLAN.md "Companion Orb" (Phases 1–4) and HANDOFF.md. Fish Audio key: `FISH_API_KEY`
  or keyring `("fish-audio", "api_key")`. TTS telemetry goes to `logs/tts_requests.jsonl` so it does not
  count against the Gemini quota. The orb server writes only the `[orb]` config section (`save_section`).
- **Service clients**: `/ws?client=terminal|orb|discord|other`; no tag = the orb renderer. Reply `display` is
  `terminal`, `both` (voice) or `all`; `speak_to` says who plays the audio (`orb`, `discord`). While attached, the service is the only writer of chat history.
  Tests must never write `memory/service.json`: `--fake` does not, unless `--service-file` is given.
- **Speakers**: every entry in `vectors.db` has a `speaker_id`: `owner` (terminal, voice, `/watch`, the owner on
  Discord) or a guest's Discord user id. Pass it to `retrieve` / `add_fact` / `has_fact`; never mix speakers.
- **Discord channels**: `[discord] channels` maps channel id -> chat title. Real ids stay out of commits. Tests never
  capture the real screen (mock `capture_primary_png` or `mss`).
- **Discord voice receive**: only in `discord_bot/.venv` (discord-ext-voice-recv, faster-whisper). It reads discord.py's
  private DAVE session: keep the exact pins, never patch the libraries. Tests fake voice_recv, davey and Whisper.
- **Discord token**: `DISCORD_TOKEN` or keyring `("discord", "token")`. Never log it.
- **Voice (STT)**: `stt/stt_service.py` runs in `stt/.venv` (Python 3.12, RealtimeSTT + faster-whisper,
  CPU int8). Never install RealtimeSTT into the main environment. The service spawns it while the orb is
  open (`[stt]` config); missing venv = voice disabled, orb unaffected. Tests never open a mic.
- **Modal animations**: never animate a modal dialog's `opacity` (it poisons Textual 8.2.8's cached
  option-list styles); use `ui.widgets.fade_in_backdrop`.
