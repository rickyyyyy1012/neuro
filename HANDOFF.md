# HANDOFF — companion orb project state

Read this first in a fresh Claude Code session. Do NOT re-read every file —
use this to orient, then read only files relevant to the next phase.

## Repo state
- master: includes Phases 1–5 + eye-clipping fix (verify with `git log --oneline -5`)
- Latest commit: 0b327ea fix: orb eyes clipped during emotion + gaze shifts
- Python tests: 195 passed (`python -m pytest -q`)
- Node tests: 57 passed (`cd orb && npm test`)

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
  refused while the orb is open (single writer).
- Phase 6 — LOCAL STT + VOICE ROUTING + ORB STATES — DONE (feat/companion-orb-stt):
  - `stt/stt_service.py` sidecar in its own Python 3.12 venv (`stt/setup.ps1`); RealtimeSTT
    external-audio mode (`use_microphone=False`), sounddevice 16 kHz PCM16 → `feed_audio()`,
    faster-whisper base.en CPU int8. JSON lines on stdout (ready / speech_start / speech_end /
    transcript / error); stdin PAUSE / RESUME / QUIT; stdin EOF = quit. stdin is polled
    (PeekNamedPipe), never a blocking read — RealtimeSTT spawns worker processes.
  - `core/stt_sidecar.py` (SttSidecar) spawns it from the orb server; missing venv / crash =
    warning on stderr, voice off, orb keeps working. Not started with `--fake`.
  - Every reply/proactive payload has `input_source` (terminal|voice|screenshot|proactive),
    `display` (terminal for terminal-typed, else both), `speak` (true). Orb shows no bubble for
    display=terminal but still speaks. Voice: `voice_transcript` broadcast, terminal shows
    `[voice] ...` then the reply. Terminal link sends `{type:"active_chat"}` so voice turns go
    to the chat on screen.
  - `orb_state` WS event: listening (cyan) / hearing (bright cyan) / thinking (violet) /
    speaking (emotion glow) / idle; renderer `<html data-orb-state>` + orb.css.
  - Echo guard: server pauses STT when a spoken reply is broadcast (not when muted); renderer
    sends playback_started/ended (audio.js tracker, also for the speechSynthesis fallback);
    resume `resume_delay_ms` after ended, or after 2 s if playback never starts (clock held
    while /tts is synthesizing that reply, since Fish can take >2 s).
  - Fix (STT silent): (1) venv lacked `silero-vad` -> RealtimeSTT fell back to torch.hub, whose
    "trust repo? (y/N)" prompt read the sidecar's stdin pipe, ate the first PAUSE and crashed
    (SileroVadError, never `ready`). Now in requirements.txt, and the sidecar swaps sys.stdin
    for devnull (commands use the saved pipe). (2) Windows default input here is the Oculus
    virtual mic (digital silence); `[stt] device_name` picks the mic (user: "High Definition").
    Sidecar stderr -> logs/stt.log: mic device, first feed, RMS every 5 s, silence warning.
    Verified: real recorder fed SAPI speech -> speech_start/end + correct transcript.
  - Fix (violet on typed chats): the server never sent `thinking` for terminal chats; the
    `--state-thinking` colour equalled the smug emotion glow shown while `speaking`. Thinking
    is now a deep violet (150,95,255) no emotion uses.
  - State visuals v2 (orb/renderer/states.js, pure + tested): the state tints the ORB BODY
    (#orb::before), adds a big halo (#state-halo, inside #orb-wrap) and a rim ring (#orb::after)
    and tints the eye glow. idle = dim neutral, no pulse; listening = cyan (0,200,255) pulse
    1.10 / 1.2 s; hearing = hot aqua (30,255,245) 1.16 / 0.7 s; thinking = violet (130,40,255)
    1.08 / 1.6 s; speaking = emotion glow + amp, unchanged. Visual check:
    `electron e2e/state_capture.js <dir>` (cwd orb/) writes state_sheet.png.
  - generate_json resilience: ```json fences / prose around the object parsed; invalid JSON
    and 5xx each retried once on the same model (429 never); final error carries a 120-char
    snippet (also in requests.jsonl `error`, and shown in the terminal via the WS `detail`
    field). [companion] max_output_tokens 512 -> 1024.
  - Unverified live: talking into the real mic with the orb open (F6).
- No avatar phase. Decision: keep the ball (old Phase 5 VRM is dropped).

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
- Memory: recent buffer scoped per chat; summary.md + vectors.db global
- JSON brain schema: reply, emotion, sfx, mood_delta, new_memory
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
- Parent-death watchdog = stdin pipe EOF (--parent-pipe); server orphan timeout 30s;
  Electron gives up 60s
- NEVER block a thread in stdin.read() in the server: on Windows it hangs every
  subprocess spawn (that was the Phase 4 "no reply" regression). Poll with
  parent_pipe_closed() instead.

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
Manual visual verification: pending user check in live app.

## Phase 5 — Unified chat — DONE (4497832)
- Terminal stays usable on F6; sends go over WS to the orb server (single writer preserved)
- Server broadcasts replies to all clients; errors go only to the sender
- Terminal connections tagged `?client=terminal` — never asked for screenshots
- F1 / F4 / Ctrl+N refused while orb is open ("Close the orb first")
- On orb close: link dropped, counter refreshed, `[orb]` reloaded, chat reloaded from disk
- Deferred:
  - Orb has no "thinking" visual for terminal-typed messages (renderer only reacts to replies)
  - Terminal doesn't stream while orb is open (reply arrives as one message)
  - Screenshot/proactive turns live in "Companion" chat only — disappear from active chat on reload

## Unverified (not yet tested with real keys — verify manually when convenient)
- Real Fish Audio voice with a real voice_id (F1 field + Fish key set)
- Real screenshot vision with a real screen image
- Proactive idle message firing
- Settings persistence across orb sessions

## Deferred / future
- Real vine_boom audio file (user supplies at assets/sfx/)
- Voice states landed in Phase 6 (continuous listening, no click/wake word). Terminal-typed
  messages still show no "thinking" state on the orb (by design: only voice does).

## Constraints (from AGENTS.md, still apply)
- No real Gemini/Fish calls in tests; FakeProvider + mocked Fish in unit tests
- No emoji in orb glyphs (text/Unicode only)
- Read model names from config.toml — never hardcode
- API keys never logged, never in config.toml, never echoed in exceptions
- pytest must stay green; node --test must stay green