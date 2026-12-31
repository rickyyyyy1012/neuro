# AGENTS.md — neuro-chat

Rules for every coding agent in this repository. How the system works, decisions, gotchas and known issues: `HANDOFF.md` (read it
first in a new session). What happened when: `docs/history.md`. For the user: `discord_bot/README.md`.

## What this is

Neuro, a personal, zero-budget AI companion on Gemini's free tier. The user talks to her mainly through a **Discord bot** (text and
voice). Behind it runs a local **companion service** (brain, memory, history, TTS). There is also a terminal chat (Textual), for
debugging and as a fallback. Windows 11 with Windows Terminal.

## Layout

| Path | What |
|---|---|
| `core/` | the service (`companion_service.py`), brain, persona, memory, history, tools, config, TTS, backups |
| `core/features/` | plug-ins of the service; contract in the docstring of `_registry.py` |
| `discord_bot/` | the bot, a client of the service; plug-ins in `features/`, contract in their `_registry.py` |
| `providers/` | the model behind `LLMProvider`: Gemini, and a fake one |
| `ui/`, `app.py` | the terminal chat |
| `launcher.py`, `neuro_tray.pyw` | start everything, with the terminal or behind a tray icon |
| `desktop/` | the desktop app, a client of the service that also starts everything: React in `src/`, Rust in `src-tauri/` |
| `service/` | the service's own venv |
| `scripts/` | manual checks: `service_check.py` (offline), `live_check.py` (spends one real request) |
| `tests/` | pytest, offline |
| `memory/`, `history/`, `backups/`, `logs/`, `.cache/` | runtime data, gitignored |

## Git and secrets

- **Never commit real Discord ids** (server, channel, user). They are in the user's local `config.toml` only; the committed one has 0
  and `{}`. To commit a new config key, stage HEAD's `config.toml` plus that key, not the working copy (`git hash-object -w`, then
  `git update-index --cacheinfo`). No `git add .`, no `commit -a`. `python scripts/check_ids.py --install` makes git refuse such a commit.
- Commit on a branch. Merge and push only when the user says so.
- `.agents/` is not ours to touch or commit.
- Keys never go into `config.toml`, code, logs or exception texts. Never log the Discord token or clipboard contents. The service
  prints its access token on stdout: never send that to a log.
- Read a stored secret with `core.keys.stored_secret`, never with `keyring` directly. The environment variable wins:

  | Secret | Environment | keyring (service, name) |
  |---|---|---|
  | Gemini | `GEMINI_API_KEY` | `neuro-chat`, `api_key` |
  | Fish Audio | `FISH_API_KEY` | `fish-audio`, `api_key` |
  | LangSearch | `LANGSEARCH_API_KEY` | `langsearch`, `api_key` |
  | Discord | `DISCORD_TOKEN` | `discord`, `token` |

- `.env*`, `logs/`, `memory/`, `history/`, `backups/` and `discord_bot/thread_registry.json` stay in `.gitignore`.

## Stack and environments

- Do not change the stack without approval: `textual`, `google-genai`, `aiohttp`, SQLite + `sqlite-vec`, `fastembed`
  (`all-MiniLM-L6-v2`, local), discord.py, TOML config (`tomllib`, `tomli-w`), `pytest`. Never add torch or `sentence-transformers`.
  In `desktop/` only: Tauri 2, React, TypeScript, Vite, Vitest.
- Three Python environments, on purpose: terminal, tray and tests on 3.15; the service on `service/.venv` (3.12); the bot on
  `discord_bot/.venv` (3.12). Do not merge them.
- A new import that the service reaches goes into `service/requirements.txt`; one of the bot into `discord_bot/requirements.txt`. The bot never imports the embedding model, sqlite-vec or google-genai.
- **Voice pins:** discord.py 2.7.1, davey 0.1.7, discord-ext-voice-recv 0.5.2a179 and faster-whisper 1.2.1 are exact. Never loosen
  them and never patch the libraries: another pair means silent calls, and listening reads discord.py's private DAVE session.

## Code

- Small, typed, focused modules. Standard library first. `pathlib.Path` for paths. Optional dependencies are imported so that the rest
  runs without them.
- `async` throughout; never block an event loop (Textual, the service, the bot). Slow work goes to a thread, SQLite stays on the
  event loop's thread.
- Model calls go through `providers/`. `ui/` never imports an SDK. The terminal's own replies stream.
- Model names live in `config.toml`, never in Python.
- Keep a prompt under about 15,000 tokens.
- Every real model call is logged to `logs/requests.jsonl` with a `source` of its own. Fish Audio logs to `logs/tts_requests.jsonl`, so
  that it does not count against the Gemini quota. The quota day starts at midnight in Los Angeles.
- A model call that nobody asked for first checks `QuotaGuard.can_proactive()`.

## Data: who may write what

- While it runs, only the service adds messages to the chat history and writes `vectors.db`. `memory/unanswered.json` and `memory/brain_view.json` are the
  service's alone.
- The **bot** is the only writer of `memory/reminders.json`. The service hands a reminder over through `memory/reminders_inbox/`.
- The bot also writes `memory/persona_notes.md` and `memory/personality.json`; the service only reads them. `memory/discord_handled.json` is the bot's alone.
- `memory/personalities.toml` is written by the user only. What is in it is private: never copy it, or a name from it, into anything that
  is committed.
- Rows of `vectors.db` are **never deleted**: `superseded_by` hides one. Every read filters `superseded_by IS NULL`.
- Every memory has a `speaker_id` (`owner`, or a guest's Discord user id). Pass it to `retrieve`, `add_fact` and `has_fact`; never mix
  speakers. A tool takes it from its `Caller`, never from the model's arguments.
- `memory/notes_to_self.md` is in everybody's prompt, so nothing personal goes in. That file, relationships, guest summaries, lessons and
  curiosity are written through `core/learned.py` only; call `valid_speaker()` before an id becomes a file name.
- The text of a reminder is never logged. That of a **private** one is never posted in a channel either, nor recorded with its command.
- Screenshots of the PC: the owner only. They are never written to disk.
- A roleplay chat (`"mode": "roleplay"` in its first line) reads no summary or facts, and changes neither memory nor mood.
- After a web search a turn may not change anything (`core/tools.py`), so that a web page cannot make Neuro act.

## Features, bot, pages

- A new feature is a module with `setup(...)` plus its name in `_registry.py`. It takes paths, model and clock from its context, never
  from the working directory.
- A slash command answers through `NeuroBot._answer`; the command log depends on it. The bot pings nobody by default.
- Every voice join and leave holds `VoiceFollow.lock`. Use `stop_playing()`, never `VoiceRecvClient.stop()`: that ends listening too.
- Never let the bot speak or post where the user is, just to test it. Close Neuro before you run anything that logs in as the bot.
- **Brain page:** text only through `textContent`; the CSP allows only our own files (no inline script or style, no CDN, no web font),
  no build step. three.js is vendored. A new file needs an entry in `ASSETS`. The token goes in a header, not in a request's address.
- **Terminal:** styles only in `ui/neuro.tcss`; three themes, no more without approval. Clipboard only through `core/clipboard.py`.
  `Ctrl+C` copies, `Ctrl+Q` quits. Never animate a modal's `opacity` (it breaks Textual 8.2.8's cached styles): use `fade_in_backdrop`.

## Tests

- `python -m pytest`, on Python 3.15 without either venv. It takes over a minute: split the files over a few parallel runs. It must be green.
- **No network and no real Gemini, Fish, LangSearch or Discord calls.** Use `FakeProvider`, `core/fakes.py` and mocks. Fake what
  only a venv has (voice_recv, davey, mss, Whisper).
- Tests never touch real data. Pass `tmp_path`: `root` to `run_backup`, `backup_root` to the service (default None = off), a path of
  their own for the thread registry. Never write `memory/service.json`, never capture the real screen.
- Terminal: `app.run_test()`. A fake Discord interaction needs `extras = {}`.
