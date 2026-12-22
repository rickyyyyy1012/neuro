# HANDOFF — Neuro project state

Read this first in a fresh Claude Code session. Do NOT re-read every file —
use this to orient, then read only files relevant to the next phase.

## Start here: after Phase 9
- **Phase 9 is on `feat/discord-9-speaker-memory-watch-tray`**, not merged. The user's live checks are open (see
  "Not confirmed live yet"). The next phase has no spec; do not start from the list of candidates below.
- Everything up to Phase 8b is on master and pushed.
- Tests: 511 Python (2026-12-22), 77 Node (not run again in Phase 9: `orb/` is unchanged). `git status` always shows ` M config.toml` and
  `?? .agents/`: both are expected, see "Working rules".

### How it fits together
```
neuro.cmd -> launcher.py: starts the service and the bot hidden, then runs the terminal chat

neuro_tray.pyw -> the service and the bot only, behind a tray icon

terminal chat (ui/, Textual)     --client=terminal--+
Discord bot   (discord_bot/)     --client=discord---+--> companion service (core/companion_service.py)
orb           (orb/, Electron)   --client=orb-------+      brain -> Gemini, history, memory, Fish TTS,
                                    WebSocket /ws          and the orb's microphone (stt/ sidecar)
```
- The service is the only writer of history and memory while the terminal is attached. Without it, the terminal
  runs by itself.
- One turn at a time for everyone (`CompanionService._busy`); a second one gets the error `busy`.

| `input_source` | Comes from | `display` | Spoken by |
|---|---|---|---|
| `terminal` | typed in the terminal | terminal (mirrored to Discord) | orb |
| `voice` | orb microphone | both | orb, or the bot while it is in a call |
| `screenshot` | the orb's button | all | same as `voice` |
| `proactive` | idle scheduler | all | same as `voice` |
| `discord` | typed in a mapped channel, `/screenshot` | all | same as `voice` |
| `discord-reaction` | emoji on one of Neuro's messages | all | nobody |
| `discord-voice` | said in the Discord call | all | same as `voice` |
| `watch` | the bot's `/watch` timer (always the owner) | all | same as `voice` |

A new source needs an entry in `INPUT_SOURCES` and `DISPLAY` (service), and a look at `_on_orb_event` in
`ui/chat.py` and `Bridge.on_event` in the bot: both skip messages that were already shown.

### Three Python environments (never mix them)
| Where | Version | For |
|---|---|---|
| `python` on PATH | 3.15 | terminal, service, tray (pystray), all tests |
| `discord_bot/.venv` | 3.12 | the bot: discord.py 2.7.1 + davey 0.1.7 (exact pins), voice_recv, faster-whisper, mss |
| `stt/.venv` | 3.12 | the orb's microphone: RealtimeSTT, torch |

Tests run in 3.15 and must fake whatever only a venv has (voice_recv, davey, mss, Whisper).

### Working rules
- **Never commit real Discord ids.** The user's server, channel and user ids are in the local `config.toml` only; the
  committed one has 0 and `{}`. To commit a new config key, stage HEAD's `config.toml` plus the key, not the
  working copy (`git hash-object -w` + `git update-index --cacheinfo`). No `git add .`, no `commit -a`.
- `.agents/` is not ours to touch or commit.
- The user sends a spec per phase, usually with a scope guard and a "Do NOT" list. Work on a branch, run pytest and
  npm, commit there. Merge and push only when the user says so.
- If a spec says to stop at a risk check, stop and report (this happened in 8b).
- Never let the bot play or post something in a call or channel the user is in just to test it.
- Close Neuro before running anything that logs in as the bot.
- The full pytest run takes over a minute: split the test files over a few parallel runs.

### Decided by the user (do NOT re-litigate)
- Screenshots of the PC: the owner only, by text and by voice, also with `voice_listen = "everyone"`.
- No patched libraries for Discord voice. Reading discord.py's private session with exact pins is accepted.
- Terminal messages are mirrored to Discord. No avatar: keep the ball.

### Known issues
- **Gemini 5xx errors** (`ServerError` in `logs/requests.jsonl`): 30 of 147 calls on 2026-12-22. After 25 of the 30
  the next call worked (usually the built-in retry), but it costs time: half of the successful calls took over 2.3 s,
  a tenth over 8.7 s. The retry in `generate_json` uses the same model; `[model] fallback` is only used after a
  network error.
- Something said in the call while an answer is still being made also gets `busy` ("Still answering").
- `logs/discord_bot.log` shows a few `CryptoError decoding packet data` lines from voice_recv in a call. Listening went
  on; the cause was not looked into.
- History does not store who spoke, and a channel's last 12 messages go into the prompt whoever is talking. So a guest
  in a channel still sees what was said in that channel, but no longer the owner's facts or summary.
- If `neuro_tray.pyw` is killed (Task Manager), its service and bot keep running, and the next tray does not stop them.

### Candidates for a next phase (ideas only, nothing decided)
- Interrupting Neuro in a call (barge-in), and queueing speech instead of answering `busy`.
- Using the fallback model when Gemini returns 5xx.
- Posting terminal messages through a webhook, so that they look like the user's own (see the TODO in PLAN.md).
- A real `vine_boom` sound (the user supplies the file in `assets/sfx/`).

## Phases
- Phase 1 — backend (brain, mood, Fish TTS client, quota, idle, orb_server) — DONE
- Phase 2 — Electron shell (transparent click-through, eyes, emotions, hover bar, drag) — DONE
- Phase 3 — WS wiring, Fish TTS playback, amplitude visuals, screenshot, F6 — DONE
- Phase 4 — proactive idle loop, screen check-in, watchdog, orb settings — DONE
- Phase 4.5 — Fish voice id in F1, orb text box removed, VRM dropped — DONE
- Phase 5 — UNIFIED CHAT — DONE (feat/companion-orb-phase5): F6 no longer locks the
  terminal. OrbSession opens a terminal WS (`/ws?client=terminal`, `session.link`);
  terminal sends `{type:"chat", text, chat_id, request_id}`; the server broadcasts every
  reply (`request_id`, `user_text`, `has_image` added) to all clients; errors go to the
  sender only; screenshots are never requested from the terminal link. On orb close the
  terminal reloads the active chat from disk (+ recent buffer). F1 / F4 / Ctrl+N are
  refused while the orb is open (single writer). Known gaps: the orb shows no "thinking" for
  terminal-typed messages (by design: only for voice), the terminal does not stream while attached (the reply
  arrives as one message), and screenshot/proactive turns are saved in the "Companion" chat only, so they vanish
  from another chat on reload.
- Phase 6 — LOCAL STT + VOICE ROUTING + ORB STATES — DONE (merged, 7dc1601):
  - `stt/stt_service.py` sidecar in its own Python 3.12 venv (`stt/setup.ps1`); RealtimeSTT
    external-audio mode (`use_microphone=False`), sounddevice 16 kHz PCM16 → `feed_audio()`,
    faster-whisper base.en CPU int8. JSON lines on stdout (ready / speech_start / speech_end /
    transcript / error); stdin PAUSE / RESUME / QUIT; stdin EOF = quit. stdin is polled
    (PeekNamedPipe), never a blocking read — RealtimeSTT spawns worker processes.
  - `[stt] device_name = "High Definition"` selects the real microphone by device-name
    substring (the Windows default was a silent Oculus virtual device);
    `silero_sensitivity = 0.4`. `logs/stt.log` is rewritten on each F6 and records the
    chosen device, per-device RMS levels every 5s, `feed_audio` traces, and silence warnings.
    To inspect live input levels, run
    `stt\.venv\Scripts\python.exe stt\stt_service.py --list-devices`.
  - `core/stt_sidecar.py` (SttSidecar) spawns it from the orb server; missing venv / crash =
    warning on stderr, voice off, orb keeps working. Not started with `--fake`.
  - Every reply/proactive payload has `input_source` (terminal|voice|screenshot|proactive),
    `display` (terminal for terminal-typed, both for voice, all otherwise since 7a), `speak` (true). Orb shows no bubble for
    display=terminal but still speaks. Voice: `voice_transcript` broadcast, terminal shows
    `[voice] ...` then the reply. Terminal link sends `{type:"active_chat"}` so voice turns go
    to the chat on screen.
  - Voice state flow: idle → listening (cyan) → hearing (aqua, fast) → thinking (deep violet)
    → speaking (emotion + amplitude) → listening. Terminal-typed messages route to the
    terminal only (no orb bubble); voice, screenshot, and proactive messages route to both.
  - `orb_state` WS event: listening (cyan) / hearing (bright cyan) / thinking (violet) /
    speaking (emotion glow) / idle; renderer `<html data-orb-state>` + orb.css.
  - Echo guard: STT is paused during TTS and resumes 350 ms after `playback_ended`, or after
    2 s if playback never starts. Renderer sends playback_started/ended (audio.js tracker,
    also for the speechSynthesis fallback).
  - Voice-turn Gemini errors: `max_output_tokens` is 1024; JSON parsing strips code fences
    and slices the JSON object. Retry once for `invalid_json` / 5xx errors, but not 429s.
    Error snippets (~120 chars) appear in the terminal and logs; inspect the `error` field in
    `logs/requests.jsonl` for voice-turn failures. Terminal-typed error text is unchanged.
  - Model and microphone start live (`logs/stt.log`).
- Phase 6.5 — PERSONA + CUE ENFORCEMENT — DONE (merged):
  - Persona uses dry wit; cues are off by default, with at most one cue per reply.
  - `[laugh]` is limited to at most one in four replies and is never consecutive.
  - `build_contents` strips cue tags from history context so the model cannot see past cues.
  - `brain.py` enforces the `[laugh]` limits and one-cue maximum after
    `parse_and_validate`, checking the last three replies. The enforced reply is what gets stored.
- Phase 7a — ALWAYS-ON SERVICE + DISCORD TEXT BOT — DONE (merged):
  - `core/orb_server.py` became `core/companion_service.py`; start it with
    `python -m core.companion_service`. It runs until Ctrl+C. F6 uses it if it is running, else starts
    its own with `--shutdown-on-last-client`. No parent-pipe watchdog any more.
  - Port + token are published in `memory/service.json`; `core/service_link.py` finds the service.
  - The terminal attaches at startup ("Service: attached"). Ctrl+Q never stops a service that
    `launcher.py` did not start.
  - `discord_bot\.venv\Scripts\python -m discord_bot.bot`: `/import`, `/chats`, `/status` (several channels since 8a).
    Setup in `discord_bot/README.md`. Terminal messages are mirrored to Discord unless
    `[discord] mirror_terminal = false`.
  - In always-on mode the mic is open only while an orb is connected.
  - The service port is `[service] port`. `[companion] port` is still in config.toml but unused.
  - Verified live (2026-12-22): Discord messages get replies, and terminal <-> Discord sync works both ways.
    Not confirmed: `/import`, and F6 with a real Electron window against the always-on service.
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
  - Replies carry `speak_to` (`orb` and/or `discord`); `speak` = it is non-empty. In a call the bot speaks and
    the orb is silent (`[discord] voice_mute_orb`); terminal-typed turns are always spoken by the orb.
  - Needs ffmpeg on PATH and the Connect + Speak permissions.
  - The bot runs in its own Python 3.12 venv (`discord_bot/.venv`) with discord.py 2.7.1 + davey 0.1.7.
    With davey 0.2 the bot lights up green but is silent: discord.py 2.7.1 never calls `prepare_transition` /
    `execute_transition` (fix not released: Rapptz/discord.py PR 10548). davey 0.1.7 has no Windows x64 wheel
    for Python 3.15. Do not patch discord.py for this (user decision).
  - Verified live (2026-12-22): `/join`, and replies heard in the call. Not yet confirmed live: `/vmute`,
    `/vcstatus`, `/leave`, a new reply cutting off the last one, and the orb staying quiet meanwhile.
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
- Phase 9 — PER-SPEAKER MEMORY, /watch, TRAY, ORB MIC PAUSE — DONE (not merged, not checked live):
  - **Memory:** `memory_entries.speaker_id` (`owner`, or a guest's Discord user id; `core.brain.speaker_key`).
    `MemoryStore` upgrades an old `vectors.db` on first open: copy to `memory/vectors.db.bak`, then `ALTER TABLE ADD
    COLUMN ... DEFAULT 'owner'` in a transaction that is undone if the row count differs. `memory_vectors` is not
    rebuilt: the KNN query filters with `entry_id IN (SELECT ...)`, which sqlite-vec applies before it counts to k.
    Facts that guests had told Neuro before are the owner's now. A guest does not get `summary.md` either.
  - **/watch:** `discord_bot/watch.py`, `[watch] interval_s = 600`, `max_per_hour = 6`. The first capture comes after one
    interval. Off by default, lost on a bot restart. The hourly count survives off/on. Errors go to the log only. A
    watch turn does not count as the user being active, so the orb still falls asleep.
  - **Tray:** `neuro_tray.pyw` (or `neuro-tray.cmd`): Open Discord, Status, Restart Bot, Quit Neuro. It uses what already
    runs and stops only what it started. Its processes have a hidden console of their own, so Ctrl+Break is sent by
    a helper (`python -m core.process_control <pid>`). The bot writes its pid to `memory/bot.lock`.
  - **Orb mic:** while the bot is in a call (`voice_state`), STT stays paused (`stt_paused_by_voice`), also with
    `voice_listen = "off"` or `/vmute`. The call is the way to talk to Neuro then. `/leave` brings the orb's mic back.
    `orb_state` does not show it.
- ONE-CLICK LAUNCHER — DONE (merged): `neuro.cmd` -> `launcher.py` = terminal chat + service + bot.
  - The two background processes share the launcher's console and are stopped with Ctrl+Break, which
    `core/process_control.py` turns into a clean Ctrl+C. Closing the window reaches them the same way.
  - The service's stdout is dropped because it prints the token. Only what the launcher started is stopped.
  - The bot refuses to run twice (named mutex in `main()`), else every message would be answered twice.
  - Slash commands are registered in the background: Discord rate-limits that call, and awaiting it kept a bot
    that was restarted within a minute offline.
  - Checked live with Ctrl+Q and with closing the window (2026-12-22): no process left behind.

### STT details (from STT branch HANDOFF)
- Silent STT root cause: `silero-vad` was not in the STT venv, so RealtimeSTT fell back to
  `torch.hub`, whose "trust this repository? (y/N)" prompt read the sidecar's stdin command pipe and
  crashed it (never `ready`). Fix: `silero-vad` is in `stt/requirements.txt`, and the sidecar swaps
  `sys.stdin` for devnull (`claim_stdin`; commands use the saved pipe).
- State colours, first version: thinking violet (150,95,255), listening cyan (0,200,255), hearing aqua
  (30,255,245). Softened in d5ab3ca; the current values in `orb/renderer/states.js` are thinking
  (112,62,196), hearing (58,176,200), and listening = idle (dim neutral, no colour or pulse).
- Visual check (cwd `orb/`): `electron e2e/state_capture.js <OUT_DIR>` writes `state_sheet.png`.

## Key decisions (do NOT re-litigate)
- Electron for orb: click-through via setIgnoreMouseEvents(true, { forward: true })
  + renderer hit-test sends over:bool to main
- Electron launched as electron.exe direct (read from node_modules/electron/path.txt),
  NOT the .cmd shim — shim orphans the window on terminate
- Eyes rendered on canvas (glow follows lid-cut shapes); pure math in eyes.js
- Window drag uses setBounds, not setPosition (mixed-DPI window-grow bug)
- preload API is window.orbBridge (not window.orb — collides with <div id="orb">)
- TTS calls log to logs/tts_requests.jsonl — separate from Gemini quota
  (requests.jsonl counts toward 500/day; don't mix them)
- Emotions exact order: neutral, happy, smug, annoyed, surprised, thinking, sleepy
- Persona prompt in core/persona.py (Neuro prompt; ends with [Limits] reply ≤ N chars)
- Fish Audio s3-pro-free: model is an HTTP HEADER, not a body field
- Fish 429: retry once after 1.5s, then raise TTSRateLimited
- Gemini key: keyring service "neuro-chat" / api_key, or env GEMINI_API_KEY
- Fish key: keyring service "fish-audio" / api_key, or env FISH_API_KEY
- Quota reset: PT midnight (America/Los_Angeles via zoneinfo, tzdata installed)
- History: history/<chat_id>.jsonl, first line is meta {"type":"meta",...}
- Orb uses its own chat titled "Companion" by default
- Memory: recent buffer scoped per chat; summary.md is the owner's; vectors.db is per speaker, across chats
- JSON brain schema: reply, emotion, sfx, mood_delta, new_memory, react
- Telemetry log_request has optional source field ("chat" | "proactive")
- Orb wake-up: F6 in terminal

## Gotcha — thinking_level vs max_output_tokens
At `[model] thinking_level = MINIMAL`, `max_output_tokens=512` is fine.
At MEDIUM/HIGH, thinking tokens count against the same budget and the JSON
truncates, causing `invalid_json` errors (symptom: "Orb error: GeminiError" on
chat/proactive; about half of requests fail). If you raise `thinking_level`
(especially in the orb, where there's no streaming retry), also raise
`[companion] max_output_tokens` proportionally (e.g. 1024 at MEDIUM, 2048 at
HIGH), or leave thinking at MINIMAL for the orb path.

## Phase 4 decisions (do NOT re-litigate)
- Proactive event is its own WS type "proactive" (also from /proactive/test)
- Proactive gate: chat in flight / orb hovered or in use / last orb chat < [idle]
  quiet_after_s, plus IdleController (not asleep, cooldown, per-hour cap) and
  QuotaGuard.can_proactive()
- Activity time in IdleController only moves forward; last_interaction_ms = "ms ago"
- Orb settings live in [orb] (theme, muted), written with save_section; never [ui] theme
- Parent-pipe watchdog removed in Phase 7a. An F6-started server exits 30 s after its last client;
  Electron gives up 60s
- NEVER block a thread in stdin.read() in the server: on Windows it hangs every
  subprocess spawn (that was the Phase 4 "no reply" regression).

## Phase 4.5 decisions (do NOT re-litigate)
- The terminal is the only text chat surface; the orb has no text box. Its only
  chat sender is the screenshot button (image + "Look at my screen.").
- Fish: model = s3-pro-free (fixed, HTTP header); voice = reference_id = [tts]
  voice_id, editable in F1 as "Fish voice ID (optional)"; blank = Fish default
  voice. Takes effect at the next F6.
- Keep the ball: no VRM/Three.js avatar.

## Fixed — orb eye clipping (Phase 5 follow-up)
Symptom: black from orb body clipped eyes on lid-based emotions (annoyed worst,
smug/thinking/sleepy affected) when gaze shifted horizontally.
Root cause: Both eyes are drawn into one offscreen layer and the lids are
destination-out cut rects 6 eye-widths wide; when sideways gaze pulls the eyes
together, one eye's cut (tilted on annoyed) erased the other eye, exposing the
black orb body.
Fixed in 0b327ea. Regression test in orb/test/eyes.test.js asserts eye
bounding boxes stay inside orb circle + canvas bounds for every emotion at gaze cap.

## Not confirmed live yet
- Phase 9: the upgrade of the real `vectors.db` (checked on a copy: 78 entries, 12 of them facts, all kept), `/watch`, the
  tray with the real service and bot (checked with stand-ins), and the orb's mic staying off during a call.
- The voice screenshot trigger (8b), `/vmute`, `/vcstatus`, `/leave`, `/import`.
- A new reply cutting off the last one in a call, and the orb staying quiet while the bot speaks.
- Emoji being left out of speech (by ear); the orb eye clipping fix (by eye).
- The orb's proactive screen check-in (`[idle] screen_checkin`, off), and orb settings surviving a restart.

Confirmed since they were first listed: the real Fish voice and proactive messages (both in the logs), and Phase 8a
as a whole (the user, 2026-12-22).

## Constraints (from AGENTS.md, still apply)
- No real Gemini/Fish calls in tests; FakeProvider + mocked Fish in unit tests
- No emoji in orb glyphs (text/Unicode only)
- Read model names from config.toml — never hardcode
- API keys never logged, never in config.toml, never echoed in exceptions
- pytest must stay green; node --test must stay green