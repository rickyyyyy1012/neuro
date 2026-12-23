# HANDOFF — Neuro project state

Read this first in a fresh Claude Code session. Do NOT re-read every file —
use this to orient, then read only files relevant to the next phase.

## Start here: after Phase 10
- **Phase 10 removed the Electron orb and the local STT sidecar.** Discord (text + voice) is the main interface, the
  terminal is for debugging and as a fallback. Everything up to Phase 10 is on master. The next phase has no spec;
  do not start from the list of candidates below.
- Phase 11 (daily backups) came after that, see "Phases".
- Phase 14 (hosted mode, fastembed) is on master, see "Phases".
- Phase 15 (the service in its own Python 3.12 venv) is on master, see "Phases".
- Phase 16 (auto voice follow) is on master, see "Phases".
- Phase 17 (reminders, diary, /search, /doc, brain dashboard, self-learning, roleplay cast; its tones were removed in Phase 20)
  is on master, see "Phases".
- Phase 20 (tones removed, `/search` through LangSearch) is on master, see "Phases". **Restart the service
  and the bot together.**
- Phase 22a (the brain page as a 3D cloud) is on master, see "Phases". Restart the service for it.
- Phase 22b (polish of that page) is on master, see "Phases".
- Phase 23 (batch 6: voice notes, `/say`, daily brief, `/mood`, `/note`, private reminders, brain page v2, tools) is on master, see
  "Phases". **Restart the service and the bot together.** Not tried in Discord yet.
- Phase 24 (Gemini fallback on 5xx, waiting messages, interrupting her in a call) is on the branch `feat/reliability-and-barge-in`,
  see "Phases". Restart the service and the bot together. The user is the only one who talks to Neuro now (2026-12-23).
- Tests: 1107 Python and 15 Node (2026-12-23); one needs fastembed, so it is skipped on Python 3.15. One of them runs the page's `test_logic.mjs`, if Node is installed. `git status` always shows ` M config.toml` and
  `?? .agents/`: both are expected, see "Working rules".

- Phase 21 (slash commands in the history) is on master, see "Phases". Restart the service and the bot together.

### How it fits together
```
neuro.cmd -> launcher.py: starts the service and the bot hidden, then runs the terminal chat

neuro_tray.pyw -> the service and the bot only, behind a tray icon

terminal chat (ui/, Textual)     --client=terminal--+--> companion service (core/companion_service.py)
Discord bot   (discord_bot/)     --client=discord---+      brain -> Gemini, history, memory, Fish TTS
                                    WebSocket /ws
```
- The service is the only writer of history and memory while the terminal is attached. Without it, the terminal
  runs by itself. The terminal looks for the service once, at startup: if the service starts later (or restarts), restart the terminal.
- One turn at a time for everyone (`CompanionService._busy`). Up to 5 messages wait; those of one person and chat are merged into one
  turn. Beyond that, and for `watch`, the error is `busy`.
- Voice exists in Discord calls only: the bot listens (faster-whisper in its own venv) and plays Fish TTS.

| `input_source` | Comes from | `display` | Spoken in the call (`speak`) |
|---|---|---|---|
| `terminal` | typed in the terminal | terminal (mirrored to Discord) | no |
| `screenshot` | an `other` client that declares it (nothing we ship) | all | yes |
| `proactive` | idle scheduler | all | yes |
| `discord` | typed in a mapped channel, `/screenshot` | all | yes |
| `discord-reaction` | emoji on one of Neuro's messages | all | no |
| `discord-voice` | said in the Discord call | all | yes |
| `watch` | the bot's `/watch` timer (always the owner) | all | yes |
| `brief` | the daily brief (`CompanionService.announce`), answers nothing | all | no |

`speak` is a bool: true only while the bot is in a call and not muted, and never for an emoji-only reply.
A new source needs an entry in `INPUT_SOURCES` (service), and a look at `_on_service_event` in `ui/chat.py` and
`Bridge.on_event` in the bot: both skip messages that were already shown.

### When Neuro speaks up by itself (proactive)
The activity signal is the user's last message on any client: typed, said in a call, or a reaction. `/watch` does not
count, starting the service does. Neuro may start a turn once `[idle] quiet_after_s` (45 s) has passed since the last turn
and its own cooldown is over (`proactive_min_s`..`max_s`, 3-7 min), at most `proactive_max_per_hour` times and within
the quota reserve. After `asleep_after_s` (10 min) without a message it stays quiet until the next one.
Until Phase 10 moving the mouse kept it awake; raise `asleep_after_s` if it is too quiet now.

### Three Python environments (never mix them)
| Where | Version | For |
|---|---|---|
| `python` on PATH | 3.15 | terminal, tray (pystray), all tests. Embeddings: the installed sentence-transformers |
| `service/.venv` | 3.12 | the companion service, with fastembed. Made by `service/setup.ps1` |
| `discord_bot/.venv` | 3.12 | the bot: discord.py 2.7.1 + davey 0.1.7 (exact pins), voice_recv, faster-whisper, mss |

A Linux host uses one 3.12 environment for everything (`requirements-hosted.txt`).

Tests run in 3.15 and must fake whatever only a venv has (voice_recv, davey, mss, Whisper).

### Working rules
- **Never commit real Discord ids.** The user's server, channel and user ids are in the local `config.toml` only; the
  committed one has 0 and `{}`. To commit a new config key, stage HEAD's `config.toml` plus the key, not the
  working copy (`git hash-object -w` + `git update-index --cacheinfo`). No `git add .`, no `commit -a`.
- `.agents/` is not ours to touch or commit.
- The user sends a spec per phase, usually with a scope guard and a "Do NOT" list. Work on a branch, run pytest,
  commit there. Merge and push only when the user says so.
- If a spec says to stop at a risk check, stop and report (this happened in 8b).
- Never let the bot play or post something in a call or channel the user is in just to test it.
- Close Neuro before running anything that logs in as the bot.
- The full pytest run takes over a minute: split the test files over a few parallel runs.

### Decided by the user (do NOT re-litigate)
- Screenshots of the PC: the owner only, by text and by voice, also with `voice_listen = "everyone"`.
- No patched libraries for Discord voice. Reading discord.py's private session with exact pins is accepted.
- Terminal messages are mirrored to Discord. No avatar and no desktop window.

### Known issues
- **Gemini 5xx errors** (`ServerError` in `logs/requests.jsonl`): 30 of 147 calls on 2026-12-22. After 25 of the 30
  the next call worked (usually the built-in retry), but it costs time: half of the successful calls took over 2.3 s,
  a tenth over 8.7 s. Since Phase 24 a 5xx goes to `[model] fallback` at once, then back to the default once more. Not in
  `stream_chat` (the terminal without a service).
- `logs/discord_bot.log` shows a few `CryptoError decoding packet data` lines from voice_recv in a call. Listening went
  on; the cause was not looked into.
- History does not store who spoke (only `as` for a roleplay character), and a channel's last 12 messages go into the prompt whoever is talking. So a guest
  in a channel still sees what was said in that channel, but no longer the owner's facts or summary.
- Slash command answers are public in their channel, also those of `/diary`, `/reminders` and refusals: `NeuroBot._answer` has no
  ephemeral option. Guests in a mapped channel can `/doc ask` about the owner's documents (as specified).
- If `neuro_tray.pyw` is killed (Task Manager), its service and bot keep running, and the next tray does not stop them.

### Candidates for a next phase (ideas only, nothing decided)
- Posting terminal messages through a webhook, so that they look like the user's own (see the TODO in PLAN.md).
- Letting the terminal join a service that starts after it.
- A screenshot for the proactive screen check-in, taken by the bot (`[idle] screen_checkin` asks in text only now).

## Phases
- Phases 1-6 — COMPANION ORB, UNIFIED CHAT, LOCAL STT — the Electron window, F6 and the STT sidecar were REMOVED in Phase 10.
  Still in use from then: brain, mood, quota, idle, Fish TTS, the service (Phase 1 `orb_server`), and its broadcast of
  every reply to all clients (Phase 5). Details are in PLAN.md (marked as removed) and in git before Phase 10.
- Phase 6.5 — PERSONA + CUE ENFORCEMENT — DONE (merged):
  - Persona uses dry wit; cues are off by default, with at most one cue per reply.
  - `[laugh]` is limited to at most one in four replies and is never consecutive.
  - `build_contents` strips cue tags from history context so the model cannot see past cues.
  - `brain.py` enforces the `[laugh]` limits and one-cue maximum after
    `parse_and_validate`, checking the last three replies. The enforced reply is what gets stored.
- Phase 7a — ALWAYS-ON SERVICE + DISCORD TEXT BOT — DONE (merged):
  - `core/orb_server.py` became `core/companion_service.py`; start it with
    `python -m core.companion_service`. It runs until Ctrl+C.
  - Port + token are published in `memory/service.json`; `core/service_link.py` finds the service.
  - The terminal attaches at startup ("Service: attached"). Ctrl+Q never stops a service that
    `launcher.py` did not start.
  - `discord_bot\.venv\Scripts\python -m discord_bot.bot`: `/import`, `/chats`, `/status` (several channels since 8a).
    Setup in `discord_bot/README.md`. Terminal messages are mirrored to Discord unless
    `[discord] mirror_terminal = false`.
  - The service port is `[service] port`.
  - Verified live (2026-12-22): Discord messages get replies, and terminal <-> Discord sync works both ways.
    Not confirmed: `/import`.
- Phase 7a.5 — ATTRIBUTION + REPLY CONTEXT — DONE (merged):
  - Terminal messages are mirrored as `**<owner_name> (terminal)** — text` (`[discord] owner_name`).
  - Discord replies send `reply_to` to the brain, which prefixes the prompt with the quoted message
    (300 characters, cues stripped, not saved to history). The terminal shows the first 60.
  - Verified live (2026-12-22).
- Phase 7a.6 — EMOJI — DONE (merged):
  - A reaction on one of Neuro's messages is a chat turn (`discord-reaction`), answered in text only.
  - Replies may contain emoji; `core/emoji.py` strips them before TTS. JSON schema has a nullable `react`:
    the emoji Neuro puts on the user's Discord message (needs the Add Reactions permission).
  - Verified live in Discord (2026-12-22). Not checked by ear: emoji being left out of speech.
- Phase 7b — DISCORD VOICE SEND — DONE (merged):
  - `/join <channel>`, `/leave`, `/vmute`, `/vcstatus`. The bot speaks replies in the call (and listens since 8b).
  - Needs ffmpeg on PATH and the Connect + Speak permissions.
  - The bot runs in its own Python 3.12 venv (`discord_bot/.venv`) with discord.py 2.7.1 + davey 0.1.7.
    With davey 0.2 the bot lights up green but is silent: discord.py 2.7.1 never calls `prepare_transition` /
    `execute_transition` (fix not released: Rapptz/discord.py PR 10548). davey 0.1.7 has no Windows x64 wheel
    for Python 3.15. Do not patch discord.py for this (user decision).
  - Verified live (2026-12-22): `/join`, and replies heard in the call. Not yet confirmed live: `/vmute`,
    `/vcstatus`, `/leave`, and a new reply cutting off the last one.
- Phase 8a — DISCORD CHANNELS, SPEAKERS, SCREENSHOTS — DONE (merged; the user confirmed it works, 2026-12-22):
  - `[discord] channels` maps channel id -> chat title. The brain finds that chat by title, or creates it (Discord
    turns only; the terminal's fallback to Companion is unchanged). Empty map = `chat_channel_id` -> Companion.
  - The committed config.toml has no real ids (see "Working rules").
  - Replies go back to the channel that asked (`Bridge._pending`), else by `chat_id` through the map, else to
    `chat_channel_id`. The terminal mirror always goes to `chat_channel_id`. Reply events now carry `chat_id`.
  - `speaker` = `{id, name, is_owner}` in the chat payload; the last line of the system instruction is
    "You are talking to Alice (guest) via Discord." ("... ricky (owner)." for everything at the PC).
    `owner_user_id = 0` makes everyone a guest; the user has set theirs.
  - `/screenshot [text]` and `screen_trigger_phrases` capture the primary monitor (`discord_bot/screen.py`, mss).
    Owner only: with `owner_user_id = 0` nobody can; a guest's phrase is normal text.
- Phase 8b — DISCORD VOICE RECEIVE — DONE (merged):
  - `discord_bot/voice_receive.py`: sink -> decrypt -> 16 kHz mono -> `Segmenter` (energy) -> Whisper -> gate ->
    `Bridge.on_speech` -> chat turn with source `discord-voice` (display all, spoken like `discord`).
  - discord-ext-voice-recv 0.5.2a179 does not decrypt Discord's E2EE (its fixes are unmerged PRs). Its sink API gives
    raw frames, so we call `VoiceClient._connection.dave_session.decrypt(user_id, davey.MediaType.audio, frame)`
    ourselves; it returns the Opus frame as bytes. No library is patched. This reads discord.py internals, so the
    bot refuses to listen with other versions than discord.py 2.7.1 + davey 0.1.7.
  - Never call `VoiceRecvClient.stop()`: it ends the listening too. Use `stop_playing()`.
  - Discord sends no packets during silence, so a sentence also ends on a timer (`VoiceReceiver.tick`).
  - Defaults: owner only; `everyone` needs a wake word, else it counts as off. Voice screenshots are owner only.
  - Decrypting and transcribing were verified in a real call (2026-12-22: 728 frames, no decrypt failure). The
    user confirmed that a spoken conversation works. Not confirmed separately: the voice screenshot trigger.
  - Limits: no barge-in.
- Phase 9 — PER-SPEAKER MEMORY, /watch, TRAY — DONE (merged, not checked live):
  - **Memory:** `memory_entries.speaker_id` (`owner`, or a guest's Discord user id; `core.brain.speaker_key`).
    `MemoryStore` upgrades an old `vectors.db` on first open: copy to `memory/vectors.db.bak`, then `ALTER TABLE ADD
    COLUMN ... DEFAULT 'owner'` in a transaction that is undone if the row count differs. `memory_vectors` is not
    rebuilt: the KNN query filters with `entry_id IN (SELECT ...)`, which sqlite-vec applies before it counts to k.
    Facts that guests had told Neuro before are the owner's now. A guest does not get `summary.md` either.
  - **/watch:** `discord_bot/watch.py`, `[watch] interval_s = 600`, `max_per_hour = 6`. The first capture comes after one
    interval. Off by default, lost on a bot restart. The hourly count survives off/on. Errors go to the log only. A
    watch turn does not count as the user being active, so Neuro still falls asleep.
  - **Tray:** `neuro_tray.pyw` (or `neuro-tray.cmd`): Open Discord, Status, Restart Bot, Quit Neuro. It uses what already
    runs and stops only what it started. Its processes have a hidden console of their own, so Ctrl+Break is sent by
    a helper (`python -m core.process_control <pid>`). The bot writes its pid to `memory/bot.lock`.
- Phase 10 — ORB AND LOCAL STT REMOVED — DONE:
  - Gone: `orb/`, `stt/`, `assets/sfx/`, `core/orb_launcher.py`, `core/stt_sidecar.py`, F6, the `orb` client tag, the
    `voice` source, `orb_state` / `voice_transcript` / `idle` events, the `activity`, `settings_*`, `playback_*`, `active_chat` and
    screenshot-request messages, `[orb]`, `[stt]`, `[sfx]`, `[discord] voice_mute_orb`, `[companion] port`, `--shutdown-on-last-client`
    (the `[service]` keys for it still work) and the CORS headers.
  - The brain's JSON has no `emotion` and `sfx` any more: only the orb used them.
  - `speak_to` (a list) became `speak` (a bool), see the table above. Service and bot must be restarted together.
  - Proactive turns follow the last message instead of the mouse, see above. The screen check-in lost its
    screenshot, which only the orb could take; `/watch` does that now.
  - Moved: `OrbLink` -> `core/service_link.py` `TerminalLink`; `core/orb_fakes.py` -> `core/fakes.py`; `scripts/orb_server_check.py`
    -> `scripts/service_check.py`. The ready line is `SERVICE_READY port=... token=...`.
- Phase 11 — BACKUPS — DONE: `core/backups.py`, `[backup]`, `CompanionService.backup_tick`.
  - One `backups/<YYYY-MM-DD-HHMM>/` (UTC) a day: `vectors.db`, `summary.md`, `mood.json`, `idle_state.json`, `recent.jsonl`
    and `history/*.jsonl`. `config.toml` only with `include_config = true` (Discord ids).
  - At startup it runs if there is none from today; on later ticks the last one must also be `interval_hours` old. So an
    interval below 24 does not give more than one a day. After a failure it waits an hour. Log: `logs/backups.log`.
  - It runs on the event loop, not in a thread (about 30 ms for a 1.6 MB `vectors.db`): on Windows a thread that is
    copying a file would make the brain's rename of that file fail. Move it if `vectors.db` ever gets large.
  - Only the service makes backups: the terminal running by itself and `--fake` do not. No restore command: stop
    everything and copy the files back into `memory/` and `history/`.
- TYPING INDICATOR — DONE: the bot shows "typing…" from `Bridge._send_turn` until the turn's reply or error, for every turn it
  sends (messages, `/screenshot`, `/watch`, speech, reactions). Not for proactive or terminal turns.
  - It also ends when the service is lost (`ServiceClient.run(on_disconnect=...)`) and after `TYPING_TIMEOUT_S` (60 s, logged).
- Phase 12a — TIME AWARENESS — DONE: the system instruction has a "Current time: ..." line, plus "Your last message to this
  user was N hours ago." when the chat has an earlier reply. Both are built per turn (`core/persona.py`, `last_reply_at` in
  `core/brain.py`) and never stored. The persona tells her not to announce the time.
  - The zone label is the OS name, so on Windows "GMT Standard Time", not "Europe/London".
  - The gap is per chat: in a shared channel it counts from her last message to anyone.
  - The two proactive seeds that asked her to comment on the time of day are gone (`core/idle.py`); do not add such seeds back.
- Phase 13 — ROLEPLAY IN DISCORD THREADS — DONE (merged, not checked live):
  - `/rp start` creates a chat with `mode` + `scenario` in its meta line, and a public thread. `/rp status | list | rename | end`.
    `discord_bot/rp.py` maps thread id -> chat id in `discord_bot/thread_registry.json` (gitignored, read at the start of the bot,
    not in the backups). The bot only picks the chat id; the brain sees from the meta that it is a roleplay.
  - In a roleplay `CompanionBrain._turn` adds `ROLEPLAY_PROMPT` at the end of the system instruction, caps at `[roleplay]
    reply_max_chars`, and skips summary, facts, gap line, `new_memory` and mood. `maybe_summarize` is only ever called by the
    terminal without a service (`ui/chat.py`), which skips it, and the rest of memory, in a roleplay too.
  - Service: `POST /rp/start`, `POST /rp/rename`, `GET /rp/meta/{chat_id}`. The title comes from the model, or is the first 40
    characters of the scenario after an error or 20 s.
  - Proactive turns go to `[discord] active_chat_id`; the scheduler skips them if that is the id of a roleplay. Titles never
    resolve to a roleplay (`_chat_titled`), so one called "Companion" cannot take over a channel.
  - The terminal does not delete an empty roleplay chat when it leaves it, as it does with normal ones.
  - `/rp list` works in mapped channels only, like `/chats`: titles are private. The other `/rp` commands work anywhere.
  - The chat payload has `channel_id`; the service writes it to its log and does nothing else with it.
  - Restart the service and the bot together: with an older service `/rp start` says that it is not reachable.
  - Limits: see Roleplay in `discord_bot/README.md`.
- Phase 14 — HOSTED MODE + FASTEMBED — DONE (merged, never run on Linux or a real host):
  - **Embedder:** `fastembed` instead of sentence-transformers. Same model: on the 80 entries of the real `vectors.db` every
    vector is identical (cosine > 0.9999999), so nothing is re-embedded. onnxruntime has no Python 3.15 wheel (1.32.0,
    December 2026), so on 3.15 `_default_load_embedder` falls back to the installed sentence-transformers and torch. Since
    Phase 15 only a terminal without a service still does that; remove `_load_sentence_transformer` when 3.15 can use fastembed.
  - RAM of the service with the model loaded: 575 MB (3.15, torch) -> 228 MB (3.12, fastembed). Measured on Windows.
  - **Whisper:** `[discord] whisper_model` (`base.en` | `tiny.en`), loaded by `/join` and freed by `/leave`. One CPU thread when
    hosted (since Phase 15; on the PC it doubled the time).
  - **Hosted mode:** see AGENTS.md and `deploy/hosted.md`. Listening is off through `[deployment] voice_listen`, a key of its
    own, because an uploaded `config.toml` has `[discord] voice_listen = "owner"`.
  - `start_hosted.sh` drops the service's stdout (it prints the token) and waits with `find_service` before it starts the bot.
    Outside Windows SIGTERM now stops the service and the bot cleanly (`stop_on_ctrl_break`).
  - discord.py caches 50 messages instead of 1000.
- Phase 15 — VENV LAYOUT — DONE (merged):
  - Terminal 3.15; service 3.12 (`service/.venv`, fastembed); bot 3.12 (`discord_bot/.venv`, voice). **Do not "fix" this
    inconsistency:** fastembed's onnxruntime has no 3.15 wheel, and davey 0.1.7 has no 3.15 win_amd64 wheel.
  - `launcher.default_service_command()` picks the interpreter, for `launcher.py` and the tray. Without `service/.venv` it uses
    our own Python and warns ("service venv missing", on the console or in `logs/tray.log`): everything works, with torch.
  - `logs/service.log` says which one is active, once the model is loaded (the first message that searches memory):
    `embedder: fastembed (384d)` or `embedder: sentence-transformers/torch (384d)`.
  - RAM of the service after a real turn: 579 MB -> 233 MB. The first reply after a start: 19 s -> 4 s.
  - **The terminal** loads its own model (with torch) only when there is no service to attach to: 79 MB instead of about 550 MB
    with `neuro.cmd`. Without a service it loads in the background after the window opens, and a message sent meanwhile waits
    ("Thinking…"). If the service stops later, the model is loaded by the first local message, which then takes about 15 s.
  - Whisper gets `cpu_threads=1` only when hosted: a 6 s sentence takes 0.7 s on the PC again, not 1.5 s.
  - `[memory] model_cache_dir = ".cache/fastembed"`: the default is the Temp folder, which Windows cleans up.
- Phase 16 — AUTO VOICE FOLLOW — DONE (merged, not checked live):
  - `[discord] auto_voice = true` (needs `voice_enabled` and `owner_user_id`). The bot joins, changes and leaves voice with the
    owner, on `guild_id` only. `/autovoice on|off` (owner only) changes it until the bot restarts; `/vcstatus` shows it.
  - It mirrors the owner: when the owner leaves, the bot leaves, also if friends are still in the channel or it came by `/join`.
  - `discord_bot/voice_follow.py`: the owner's voice events, plus a check at the start and every 25 s for what was missed (also
    the bot being kicked). The check only joins, it never leaves: a bot sent to friends by `/join` stays. So if the event
    of the owner leaving is ever lost, the bot stays in the call until `/leave`.
  - Suppression: after `/leave` it stays out until the owner leaves or changes channel, or `/join`. A `/join` to another channel
    than the owner's holds it there in the same way; otherwise the next check would undo the `/join`.
  - AFK and stage channels are not joined; the bot stays where it was. `/vmute` survives a move, but not leaving.
  - A channel it cannot join is tried again after 60 s at the earliest. The same problem is logged once as a warning.
- Phase 17 — EIGHT FEATURES — DONE (not checked live). `FEATURE_MATRIX.md` has the files and tests of each.
  - **Scaffold:** the two `_registry.py` files. Service features get a `FeatureContext`; the bot's get the bot itself.
  - **Reminders:** `/remind in <10s..30d> <text>`, `/reminders`, `/unremind <id>`. The BOT writes `memory/reminders.json`, the
    service has no part in it. Checked every 20 s, posted before it is removed; it can ping only the one who asked.
  - **Diary:** `/diary today | list | show <day>`, owner only (Discord allows no plain `/diary` next to subcommands). One entry per
    local day in `memory/diary/`, never rewritten: an entry made at noon does not know the evening. Delete the file to redo it.
  - **/search:** see Phase 20.
  - **Doc RAG:** `/doc add | ask | list | remove`, `memory/doc_vectors.db`. Embedding in a thread, SQLite on the event loop.
  - **Brain dashboard:** tray "Open Brain", or `/brain?token=` with the token from `memory/service.json`.
  - **Self-learning:** `vectors.db` gets new columns and a `relations` table at the first start (copy first:
    `memory/vectors.db.pre-consolidation.bak`; checked on a copy of the real one: 81 entries, all identical). A search ranks by
    similarity x importance x 0.97^days since last use. `core/features/consolidation.py` runs the nightly pass,
    `guest_summary.py` the summaries of guests. The prompt alone keeps paraphrased personal facts out of `notes_to_self.md`; the
    code only catches names, ids and word-for-word copies. State: `memory/consolidation.json`; log: `logs/consolidation.log`.
  - **Curiosity:** the first question of a speaker is offered in each of their turns until a reply asks it (`learned.is_asked`: a
    question mark and half of the longer words).
  - **Roleplay cast:** `Cast: Name | voice_id` in the scenario, also several in one line. `[as: Name]` is cut off the reply and
    kept as `"as"` in the history, so that the model still knows who spoke. `BrainResult.voice_id` carries the voice to the TTS.
- Phase 20 — LANGSEARCH, NO TONES — DONE (merged; the user confirmed that it works, 2026-12-23):
  - **Voice variety is gone** (`tone` in the brain's JSON, `[tts.voices]`): one voice, `[tts] voice_id`. Only roleplay characters
    have another one.
  - **/search:** one LangSearch request (at most 5 pages, 1500 characters of each), then one ordinary `generate_text` call that
    answers from them and cites [1], [2]. No results = no model call. The numbers in the Sources list are those in the answer, so a
    link that does not fit leaves a gap. Links in the model's own text are made unclickable.
  - Gemini's Google Search grounding is removed from `GeminiProvider`. Do not add it back.
- Phase 21 — SLASH COMMANDS IN THE HISTORY — DONE (merged; the user confirmed that it works, 2026-12-23):
  - Every slash command becomes two messages in the chat of its channel: `/search weather`, or `/remind in duration=5m text=tea` with
    several options (at most 200 characters of them, a file as `file:<name>`), and the answer (at most 800). A command that fails
    is recorded as `[error] <exception type>`, and now also tells the user. It costs no Gemini request.
  - Hook: discord.py's `on_app_command_completion` and the command tree's error handler. The answer is what `_answer` sent, else
    Discord's original response, else "Ran /<name> <args>."
  - Not recorded: commands in unmapped channels, in a roleplay (`[discord] record_commands_in_roleplay = true` changes that), and
    everything with `[discord] record_commands = false`. Nor what is done in the terminal (F1, F4, ...).
  - `POST /history/append` finds a chat by id or title but never creates one (400). So a channel whose chat does not exist yet
    records nothing until the first normal message in it.
  - The turns also go to `vectors.db` under the speaker's id, except in a roleplay. `recent.jsonl` only gets them if the owner used the
    command in the chat that is open in the terminal; ordinary Discord turns never go there.
  - A failed append is not tried again: after a timeout it may have been written, and would be there twice.
  - Commands take up some of the 12 messages of history in a prompt, and `/diary today` reads them as part of the day.
- Phase 22a — CONSTELLATION BRAIN — DONE (merged; looked at in a browser with made-up data and with a
  copy of the real memory, not yet through the real service and tray):
  - **Page:** `brain_ui_assets/`: `app.js` (page), `cloud.js` (three.js scene), `logic.mjs` (pure helpers, `test_logic.mjs`),
    `vendor/three.module.min.js` 0.170.0. Tabs Mind, Memories, Learnings, Activity; a drawer per memory; search; labels; focus mode.
  - **`/brain/data`** (`BrainUI.snapshot`): `version, generated_at, stats, people, nodes, edges, mood, recent_events, notes_to_self,
    relationships, curiosity, consolidation_history, diary_entries`. Node ids are `mem:<rowid>`. `mood_history` and `recent_facts` are gone from it
    (`memory/mood_history.jsonl` is still written). `recent_events` are derived, there is no event log.
  - **Layout** (`brain_layout.py`): the owner's lobe is at (0.25, 0, 0), the guests' on a tilted ring of radius 0.6. In a lobe (radius 0.35):
    the first three principal components of the stored embeddings, then facts that nearly cover each other are pushed apart. Fewer than 3
    vectors: places from a hash of the row id. A new fact moves its lobe a little; the page glides there.
  - The layout is kept while the same facts are shown: 20 ms for 100 facts, but 0.4 s for 600, on the event loop.
  - Guests' names are not stored anywhere, so `name` is their id and the page shows "guest …6789". Colours go by order of appearance;
    the fifth guest has the colour of the first.
  - **Motion:** slow orbit, drift, breathing; a pulse for a recalled memory (poll every 5 s); a burst for a new one; a sweep after a
    consolidation; lens around the cursor. `prefers-reduced-motion` turns all of it off.
  - The token goes in a header, not in the address of `/brain/data`: a failed request would show it in the browser console. After a restart
    of the service it is a new one, so an open page says "link expired" and has to be opened from the tray again.
- Phase 22b — BRAIN POLISH — DONE (merged; checked in a browser with made-up data):
  - 800 ambient points in an ellipsoid (1, 0.72, 0.72), fading to its rim. `cloud.js` puts the server's places into the same one, so
    nothing lies outside it and it no longer grows with the data. `SCALE` = its size in the window.
  - Relations have alpha 0.16-0.20, neighbours 0.08-0.10; x1.6 on hover, x2 in a pulse. Entrance: memories appear 40 ms apart from the
    middle outwards (4 s at most for all).
  - Enter in the search flies to `bestMatch` (typed words, then importance, then last use) and opens it; one Esc undoes all of it.
  - `stats.relations` is new; `stats.topics` counts the different topics of the shown facts, without regard to case.
  - Light along the edges, bloom, timeline and focus on one person came with Phase 23.
- Phase 23 — BATCH 6 — DONE (merged; tests, a browser with made-up data, and a few real Gemini turns on a throwaway memory; nothing in
  Discord). `FEATURE_MATRIX.md` has the files. Settings: `[voice_notes]`, `[tts_say]`, `[brief]` (off), `[reminders] dm_option`, `[brain_ui]
  actions_enabled / bloom_default`, `[tools]`.
  - **Tools:** one call shape. google-genai 3.12 and both of our models take `tools` and `response_schema` in the same request; the
    answer is either function calls or the final JSON (checked live 2026-12-23). `generate_json_with_tools` sends the model's content back
    unchanged, because it holds the thought signatures. gemini-3.1-flash-lite went on calling the same tool, so after `max_rounds` the
    tools are switched off (mode NONE). A turn costs 1 to 4 requests; mind the 15 a minute of the free tier.
  - The history does not show tool calls. In a live check the model set the same reminder again one message later, so the prompt
    now lists the last calls of that person in that chat (`ToolBox.already_done`, in memory only), and `set_reminder` answers `already_set` for the same text due within 15 minutes.
  - "Reply with JSON only" in the persona made the model claim "Got it" without calling the tool (2 of 3 times). `persona.with_tools` swaps that line
    for one that puts the tool first: 9 of 9 right decisions in a small live check. Measure again after changing `TOOLS_PROMPT`.
  - After a web search nothing can be changed in that turn, and `new_memory` is dropped too.
  - No screenshot tool: it would need a request from the service to the bot. The trigger phrases and `/screenshot` are there.
  - **Voice notes:** at most 5 minutes of a file. faster-whisper cannot open files with PyAV 19, see `decode_audio`.
  - **Daily brief:** `memory/brief_state.json`, `logs/brief.log`. Public in its channel. Tries again 15 minutes after a failure.
  - **Private reminders:** if Discord refuses the direct message, the user is told once and it is tried for about a day. An older version of
    the code would post the text in the channel.
  - **/note** is public in its channel and in the chat history. There is no `/note remove`: edit `memory/persona_notes.md`.
  - **Brain page:** forgetting hides the fact only. The messages it came from can still be recalled. Undo lasts 12 seconds; no unpin.
- Phase 24 — RELIABILITY + BARGE-IN — DONE (tests; not tried in a real call):
  - **5xx:** default -> `[model] fallback` -> 1 s -> default. Thought signatures of one model are accepted by the other, so this also
    works between tool rounds (checked live, both ways).
  - **Waiting messages:** `_handle_chat` / `_take`. A merged turn has the `request_id` of the last message, and `merged` with the others,
    so that the bot can end their typing.
  - **Barge-in** (`[discord] barge_in`): `VoiceReceiver.hear`. `BARGE_IN_S` = 0.4 s of frames above `BARGE_RMS` stop the playback. These numbers
    are guesses until someone tried them in a call. The history keeps the whole answer, also if she was cut off.
- ONE-CLICK LAUNCHER — DONE (merged): `neuro.cmd` -> `launcher.py` = terminal chat + service + bot.
  - The two background processes share the launcher's console and are stopped with Ctrl+Break, which
    `core/process_control.py` turns into a clean Ctrl+C. Closing the window reaches them the same way.
  - The service's stdout is dropped because it prints the token. Only what the launcher started is stopped.
  - The bot refuses to run twice (named mutex in `main()`), else every message would be answered twice.
  - Slash commands are registered in the background: Discord rate-limits that call, and awaiting it kept a bot
    that was restarted within a minute offline.
  - Checked live with Ctrl+Q and with closing the window (2026-12-22): no process left behind.

## Key decisions (do NOT re-litigate)
- TTS calls log to logs/tts_requests.jsonl — separate from Gemini quota
  (requests.jsonl counts toward 500/day; don't mix them)
- Persona prompt in core/persona.py (Neuro prompt; ends with [Limits] reply ≤ N chars)
- Fish Audio s3-pro-free: model is an HTTP HEADER, not a body field
- Fish 429: retry once after 1.5s, then raise TTSRateLimited
- Gemini key: keyring service "neuro-chat" / api_key, or env GEMINI_API_KEY
- Fish key: keyring service "fish-audio" / api_key, or env FISH_API_KEY
- LangSearch key: keyring service "langsearch" / api_key, or env LANGSEARCH_API_KEY
- Quota reset: PT midnight (America/Los_Angeles via zoneinfo, tzdata installed)
- History: history/<chat_id>.jsonl, first line is meta {"type":"meta",...}; a roleplay also has "mode" and "scenario"
- Turns without a chat id go to `[discord] active_chat_id` (default "Companion"; the user's own chat is titled "chat")
- Memory: recent buffer scoped per chat; summary.md is the owner's; vectors.db is per speaker, across chats
- JSON brain schema: reply, mood_delta, new_memory, react
- Telemetry log_request has optional source field ("chat" | "proactive" | "title" | "diary" | "search" | "doc" |
  "consolidation" | "summary" | "brief"), and `tool_rounds` on requests that could use tools

## Gotcha — thinking_level vs max_output_tokens
At `[model] thinking_level = MINIMAL`, `max_output_tokens=512` is fine.
At MEDIUM/HIGH, thinking tokens count against the same budget and the JSON
truncates, causing `invalid_json` errors (symptom: "Companion error: GeminiError" on
chat/proactive; about half of requests fail). If you raise `thinking_level`
(there is no streaming retry in the service), also raise
`[companion] max_output_tokens` proportionally (e.g. 1024 at MEDIUM, 2048 at
HIGH), or leave thinking at MINIMAL.

## Phase 4 decisions that still apply (do NOT re-litigate)
- Proactive event is its own WS type "proactive" (also from /proactive/test)
- Activity time in IdleController only moves forward
- Never block a thread in stdin.read() in the service: on Windows it hangs every subprocess spawn
- Fish: model = s3-pro-free (fixed, HTTP header); voice = reference_id = [tts]
  voice_id, editable in F1 as "Fish voice ID (optional)"; blank = Fish default
  voice. Takes effect when the service restarts.

## Not confirmed live yet
- Phase 23: everything in Discord, and the brain page with the real service.
- Phase 17: everything with the real Gemini, Discord and Fish.
- Phase 22a: "Open Brain" from the tray with the real service.
- Phase 16: everything in a real call (join, move, leave, `/leave` while you stay, `/autovoice off`).
- Phase 14: everything on Linux (the packages resolve for it; the start script ran under Git Bash only), and `/join` + `/leave`
  with the new Whisper loading in a real call.
- Phase 13: everything in Discord (`/rp`, threads, how well the model plays along).
- Phase 9: the upgrade of the real `vectors.db` (checked on a copy: 78 entries, 12 of them facts, all kept), `/watch`, and the
  tray with the real service and bot (checked with stand-ins).
- The voice screenshot trigger (8b), `/vmute`, `/vcstatus`, `/leave`, `/import`.
- A new reply cutting off the last one in a call, and Phase 24's interrupting.
- Emoji being left out of speech (by ear).

Confirmed since they were first listed: the real Fish voice and proactive messages (both in the logs), and Phase 8a
as a whole (the user, 2026-12-22).

## Constraints (from AGENTS.md, still apply)
- No real Gemini/Fish calls in tests; FakeProvider + mocked Fish in unit tests
- Read model names from config.toml — never hardcode
- API keys never logged, never in config.toml, never echoed in exceptions
- pytest must stay green