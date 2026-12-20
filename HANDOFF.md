# HANDOFF — companion orb project state

Read this first in a fresh Claude Code session. Do NOT re-read every file —
use this to orient, then read only files relevant to the next phase.

## Repo state
- master: includes Phases 1, 2, 3 (verify with `git log --oneline -5`)
- Current branch at handoff time: feat/companion-orb-phase3, committed 2d9ed98
- Python tests: 185 passed (`python -m pytest -q`) after Phase 4.5
- Node tests: 55 passed (`cd orb && npm test`) after Phase 4.5

## Phases
- Phase 1 (backend logic: brain, mood, TTS client, quota, idle, orb_server) — DONE, merged
- Phase 2 (Electron shell: transparent click-through window, eyes, emotions, hover bar, drag) — DONE, merged
- Phase 3 (WS wiring, Fish TTS playback, amplitude visuals, screenshot vision, F6 launch) — DONE on feat/companion-orb-phase3, merged after manual verification
- Phase 4 (proactive idle loop, screen check-in opt-in, orphan watchdog, orb settings panel) — DONE on
  feat/companion-orb-phase4 (see PLAN.md "Phase 4"); manual idle/proactive check pending
- Phase 4.5 (Fish voice ID in F1 settings, orb text box removed) — on feat/companion-orb-phase4
- No avatar phase: decision is to keep the ball (the old Phase 5 VRM avatar is dropped)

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
- Orb wake-up: F6 in terminal; terminal input disabled while orb open

## Unverified after Phase 3
- Real Fish Audio call (Phase 1-3 all used a TTS stub or tone)
- Real Gemini call from the orb (Phase 3 tests used --fake server)
- Real screenshot vision with a real screen image

## Manual verification pending (do BEFORE Phase 4)
- [ ] F6 in terminal launches orb without errors
- [ ] Real Gemini reply + real Fish TTS plays audibly
- [ ] Amplitude pulses eyes/glow with actual syllables
- [ ] Screenshot button captures real desktop; orb hides briefly
- [ ] Mute, pop-back, Ctrl+Q in orb resume terminal cleanly
- [ ] logs/requests.jsonl has ok:true source:chat; logs/tts_requests.jsonl has 1 entry

## Phase 4 decisions (do NOT re-litigate)
- Proactive event is its own WS type "proactive" (also from /proactive/test)
- Proactive gate: chat in flight / orb hovered or in use / last orb chat < [idle] quiet_after_s,
  plus IdleController (not asleep, cooldown, per-hour cap) and QuotaGuard.can_proactive()
- Activity time in IdleController only moves forward; last_interaction_ms = "ms ago", not a timestamp
- Orb settings live in [orb] (theme, muted), written with save_section; never [ui] theme
- Parent-death watchdog = stdin pipe EOF (--parent-pipe); server orphan timeout 30 s; Electron gives up 60 s
- NEVER block a thread in stdin.read() in the server: on Windows it hangs every subprocess spawn
  (that was the Phase 4 "no reply" regression). Poll with parent_pipe_closed() instead.

## Phase 4.5 decisions (do NOT re-litigate)
- The terminal is the only text chat surface; the orb has no text box. Its only chat sender is the
  screenshot button (image + "Look at my screen.").
- Fish: model = s3-pro-free (fixed, HTTP header); the voice is reference_id = [tts] voice_id,
  editable in F1 as "Fish voice ID (optional)"; blank = Fish default voice. Takes effect at the next F6.
- Keep the ball: no VRM/Three.js avatar.

## Deferred / future
- Real vine_boom audio file (user supplies at assets/sfx/)
- Future (not now): click the orb → listening pulse (colour A) → thinking (colour B) → speaking
  (existing amplitude visuals). Needs TTS/voice-driven interaction first.

## Constraints (from AGENTS.md, still apply)
- No real Gemini/Fish calls in tests; FakeProvider + mocked Fish in all unit tests
- No emoji in orb glyphs (text/Unicode only)
- Read model names from config.toml — never hardcode
- API keys never logged, never in config.toml, never echoed in exceptions
- pytest must stay green; node --test must stay green