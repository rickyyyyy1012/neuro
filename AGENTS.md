# AGENTS.md — neuro-chat

Instructions and conventions for any coding agent working in this repository.

## Project Overview

`neuro-chat` is a personal, zero-budget, terminal-based AI chatbot with a
coding-agent-style TUI (inspired by Claude Code), and a Discord bot (text and voice), which is the main way to
talk to it. The TUI:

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
- **Embeddings**: Local `all-MiniLM-L6-v2` through `fastembed` (ONNX, zero API calls). Never add torch or
  `sentence-transformers` as a dependency. fastembed does not install on Python 3.15 yet (no onnxruntime wheel),
  so the service has its own 3.12 venv. On 3.15 `core/memory.py` uses a `sentence-transformers` that is already installed.
  The vectors are the same.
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
├── service/               # the service's own Python 3.12 venv on the PC: requirements.txt, setup.ps1
├── start_hosted.sh        # Linux host: service + bot in one Python 3.12 environment (requirements-hosted.txt)
├── deploy/hosted.md       # how to deploy that
├── launcher.py            # terminal chat + hidden service and Discord bot, stopped together
├── neuro_tray.pyw         # double-click: service + Discord bot behind a tray icon, no terminal
├── neuro-tray.cmd         # the same, if .pyw files do not open with pythonw
├── providers/
│   ├── base.py            # LLMProvider ABC
│   ├── fake.py            # FakeProvider (offline streaming)
│   └── gemini.py          # Gemini provider (stream_chat + generate_json)
├── core/
│   ├── config.py          # TOML config loader/saver, hosted mode
│   ├── keys.py            # secrets from the OS credential store (never when hosted)
│   ├── history.py         # per-chat transcripts in history/<chat_id>.jsonl
│   ├── memory.py          # SQLite + sqlite-vec memory, per speaker
│   ├── telemetry.py       # JSONL request logger (with `source`)
│   ├── quota.py           # companion daily quota guard
│   ├── mood.py            # companion mood (memory/mood.json)
│   ├── persona.py         # companion system prompt
│   ├── brain.py           # companion single-call JSON turns
│   ├── idle.py            # idle/sleep + proactive scheduler
│   ├── learned.py         # notes to self, relationship notes, guest summaries, curiosity (files in memory/)
│   ├── tools.py           # what the model may call during a turn (memory, reminders, search, dice)
│   ├── features/          # plug-ins of the service, see _registry.py: diary, web_search, doc_rag, brain_ui, consolidation,
│   │                      #   guest_summary, tts_say, daily_brief; plus brain_layout.py (3D positions for brain_ui), reminders.py and
│   │                      #   persona_notes.py (storage for the bot) and cast.py (roleplay characters)
│   ├── backups.py         # daily backups/<YYYY-MM-DD-HHMM>/ of memory + history
│   ├── tts.py             # Fish Audio TTS client (Neuro's voice in Discord calls)
│   ├── companion_service.py # always-on local service: brain, WS, TTS, history API (aiohttp)
│   ├── service_link.py    # finds/joins the running service (memory/service.json); the terminal's TerminalLink
│   ├── process_control.py # Ctrl+Break = clean stop; single-instance claim; pid file (memory/bot.lock)
│   └── fakes.py           # FakeBrain / FakeTTS for tests and `--fake`
├── ui/
│   ├── chat.py            # ChatApp, TranscriptLog, PasteInput
│   ├── settings.py        # keyboard-only SettingsScreen modal
│   ├── history.py         # keyboard-only HistoryScreen popup (F4)
│   ├── theme.py           # themes + icon sets
│   ├── widgets.py         # transcript entries + Rich renderers
│   └── neuro.tcss         # the single stylesheet
├── discord_bot/           # Discord bot (text + voice), a client of the service, own Python 3.12 venv (see its README.md)
│   └── features/          # plug-ins of the bot, see _registry.py: reminders, diary, web_search, doc_rag, tts_attach (/say),
│                          #   voice_notes, misc_cmds (/mood, /note)
├── scripts/               # manual checks: live_check.py (1 real request), service_check.py (offline)
├── tests/                 # pytest suite (offline only)
├── memory/                # gitignored runtime data
├── history/               # gitignored chat transcripts
├── backups/               # gitignored daily backups
└── logs/                  # gitignored runtime logs
```

## Conventions

- Keep modules small, typed, and focused.
- Use `pathlib.Path` for paths (Windows-friendly).
- Prefer stdlib (`tomllib`, `dataclasses`, `abc`, `asyncio`, `json`).
- Handle optional dependencies cleanly so Milestone 1 runs without `google-genai`,
  `keyring`, `sqlite-vec`, or `fastembed`.
- Message format passed to `LLMProvider.stream_chat(messages, system)`:
  a sequence of dicts `{"role": "user" | "assistant", "content": str}`.

## Running the App & Tests

- **First-time setup**: `powershell -ExecutionPolicy Bypass -File service\setup.ps1` for the service's venv, and the bot's venv as
  in `discord_bot/README.md`. The launchers then use both.
- **Three environments, on purpose**: terminal, tray and tests on 3.15; the service on `service/.venv` (3.12); the bot on
  `discord_bot/.venv` (3.12). A new import in `core/` or `providers/` that the service reaches goes into
  `service/requirements.txt` and `requirements-hosted.txt` too. Tests never need either venv.
- **Run everything**: double-click `neuro.cmd` (or `python launcher.py`). Ctrl+Q stops the service and the bot it
  started; ones that were already running are left alone. Logs: `logs/service.log`, `logs/discord_bot.log`.
- **Run without a terminal**: double-click `neuro_tray.pyw` (service + bot, tray icon). "Quit Neuro" stops only what
  the tray started. Log: `logs/tray.log`.
- **Run the app**: `python -m app`
- **Run the companion service** (optional, always-on): `service\.venv\Scripts\python -m core.companion_service`. The terminal attaches
  to it at startup ("Service: attached"); without it the terminal runs locally as before.
- **Run the Discord bot**: `discord_bot\.venv\Scripts\python -m discord_bot.bot` (needs the service; setup in `discord_bot/README.md`).
  It runs in its own Python 3.12 venv: discord.py 2.7.1 + davey 0.1.7 are pinned as a pair (davey 0.2 = silent
  calls). The main environment only needs discord.py for the tests.
- **Run tests**: `python -m pytest`
- **Default test/dev provider**: `FakeProvider` (configured via `[app] provider = "fake"` in `config.toml`).
- **Keybindings**: `F1` settings modal, `F2` copy last assistant response, `F3` cycle theme (persisted), `F4` chat history popup, `Ctrl+N` / `Ctrl+L` new chat (same action; the old chat stays in history), `Ctrl+C` copy selection (does **not** quit), `Ctrl+V` / right-click paste, `Ctrl+Q` quit.
- **UI themes**: Three Textual themes in `ui/theme.py` — `midnight` (default), `mono`, `amber`; selected by `[ui] theme`, switchable with `F3` or the settings modal. Do not add more without approval. All styles live in `ui/neuro.tcss`.
- **Clipboard**: Always use `core/clipboard.py` (`pyperclip` with Textual OSC 52 / `App.clipboard` fallback). Never log clipboard contents.
- **Chat history**: `core/history.py` stores one `history/<chat_id>.jsonl` per chat (first line is a
  `{"type": "meta", ...}` record; ids are `YYYY-MM-DD-HHMM[-N]`); `history/last.json` remembers the active
  chat. Switching chats rewrites `memory/recent.jsonl` from that chat's history; `summary.md` and
  `vectors.db` stay global. Titles are never LLM-generated, except for a roleplay that was started without one.
- **Roleplay**: a chat whose meta line has `"mode": "roleplay"` and a `"scenario"`; no `mode` = a normal chat. It is the chat
  that decides, on every client. A roleplay turn uses no summary, facts or gap line and changes neither memory nor mood.
  `discord_bot/thread_registry.json` (gitignored) maps Discord threads to these chats; tests pass their own path or none.
- **Backups**: the service's scheduler loop calls `CompanionService.backup_tick`; `[backup]` in `config.toml`. Tests must
  never write the real `backups/`: pass `root=tmp_path` to `run_backup`, and `backup_root` to the service (default None = off).
- **Features**: a new one is a module in `core/features/` and/or `discord_bot/features/` with `setup(...)`, plus its name in that
  folder's `_registry.py`, whose docstring is the contract (`tick`, `routes`, `close`; `bot._answer`, `bot.add_loop`). It takes
  paths, model and clock from the context, never from the working directory. Tests and `--fake` run without features.
- **Model calls of features**: `GeminiProvider.generate_text` / `generate_json` with a `source` of their own. A call nobody asked for
  first checks `QuotaGuard.can_proactive()`.
- **Learned files**: only through `core/learned.py`. `notes_to_self.md` is in every guest's prompt, so nothing personal goes in;
  everything else there is shown to its own speaker only. `valid_speaker()` before an id becomes a file name.
- **vectors.db rows are never deleted**: `superseded_by` hides one. Reads must filter `superseded_by IS NULL`.
- **Brain dashboard**: page text only through `textContent` (facts come from guests); the CSP allows only our own files, so no inline
  styles or scripts. three.js 0.170.0 is vendored (`brain_ui_assets/vendor/README.txt`): no CDN, no web fonts, no build step. A new
  file needs an entry in `ASSETS`. Its only write is `POST /brain/action` (`[brain_ui] actions_enabled`): pin (topic `pinned`, which the
  nightly pass respects), boost, forget (`superseded_by = 'manual'`) and restore, which undoes only a `'manual'` one. Positions come from `core/features/brain_layout.py` (needs numpy; deterministic).
- **Quota day**: `core/telemetry.today_ok_count()` counts from midnight America/Los_Angeles (Gemini's
  reset), which needs the `tzdata` package on Windows.
- **Fish Audio**: key in `FISH_API_KEY` or keyring `("fish-audio", "api_key")`. TTS telemetry goes to
  `logs/tts_requests.jsonl` so it does not count against the Gemini quota.
- **Service clients**: `/ws?client=terminal|discord|other`; no tag = `other`. Reply `display` is `terminal` or `all`;
  `speak` (bool) means the Discord bot says it in its call. While attached, the service is the only writer of chat history.
  Tests must never write `memory/service.json`: `--fake` does not, unless `--service-file` is given.
- **Speakers**: every entry in `vectors.db` has a `speaker_id`: `owner` (terminal, `/watch`, the owner on
  Discord) or a guest's Discord user id. Pass it to `retrieve` / `add_fact` / `has_fact`; never mix speakers.
- **Discord channels**: `[discord] channels` maps channel id -> chat title. Real ids stay out of commits. Tests never
  capture the real screen (mock `capture_primary_png` or `mss`).
- **Discord voice receive**: only in `discord_bot/.venv` (discord-ext-voice-recv, faster-whisper). It reads discord.py's
  private DAVE session: keep the exact pins, never patch the libraries. Tests fake voice_recv, davey and Whisper.
- **Auto voice follow**: `discord_bot/voice_follow.py`, `[discord] auto_voice` (default true). Every join and leave, by hand or
  automatic, holds `VoiceFollow.lock`. It only logs, it never posts in a channel.
- **Hosted mode**: `[deployment] mode = "hosted"`, or `NEURO_HOSTED=1` (wins). `load_config` applies its settings; the bot
  sees `DiscordConfig.hosted`. No screenshots, no keyring. Local behaviour must not depend on it. Read secrets with
  `core.keys.stored_secret`, never `keyring` directly. `*.sh` files keep LF line endings.
- **LangSearch** (`/search`): key in `LANGSEARCH_API_KEY` or keyring `("langsearch", "api_key")`. Its calls are in
  `logs/requests.jsonl` as provider `langsearch`, which `core/telemetry.py` leaves out of the Gemini quota. No Gemini grounding.
- **Messages in the bot**: `discord.Client` has no `add_listener`; `NeuroBot.add_listener(fn, "on_message")` is ours, and `True` from `fn`
  means that the bridge does not get the message. Never define a second `on_message`.
- **Announcing**: a message that no turn made goes out through `ctx.announce` (service), which also writes it into the chat's history.
- **Private reminders**: whatever shows a `Reminder` in a channel, a prompt or a log leaves the text out if it is `private`.
- **Voice notes**: decode audio files with `voice_receive.decode_audio`, never by giving faster-whisper a file: 1.2.1 cannot open
  files with PyAV 19. Tests cannot notice, because only the bot's venv has them. Log the filename, never the transcript.
- **Tools of the brain**: `core/tools.py` (`TOOLS`, `ToolBox`). Whose data a tool touches comes from `Caller`, never from the arguments.
  A tool that changes something has `changes=True`: it is refused after a web search in the same turn. It must also survive being called
  again in a later turn, because the chat history does not show tool calls. Descriptions cost tokens on every turn. Calls are in
  `logs/tool_calls.jsonl`, never with the text of a reminder.
- **Reminders**: the bot is the only writer of `memory/reminders.json`. The service hands one over with
  `core.features.reminders.hand_over` (`memory/reminders_inbox/`, one file each) and reads with `pending_for`.
- **Command log**: `discord_bot/command_log.py` writes every slash command and its answer into the channel's chat through
  `POST /history/append` (no model call). A command answers through `NeuroBot._answer`, whose `respond` notes the text for it. Test
  fakes of an interaction need `extras = {}`.
- **Discord token**: `DISCORD_TOKEN` or keyring `("discord", "token")`. Never log it.
- **Proactive turns**: the only activity signal is the user's last message on any client (`/watch` does not count).
- **Modal animations**: never animate a modal dialog's `opacity` (it poisons Textual 8.2.8's cached
  option-list styles); use `ui.widgets.fade_in_backdrop`.
