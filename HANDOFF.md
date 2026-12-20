# HANDOFF — companion orb project state

Read this first in a fresh Claude Code session. Do NOT re-read every file —
use this to orient, then read only files relevant to the next phase.

## Repo state
- master: includes Phases 1, 2, 3, 4, 4.5 (verify with `git log --oneline -5`)
- Latest commit: 8840535 on feat/companion-orb-phase4 (Phase 4.5). If master
  does not contain it yet, merge: `git checkout master && git merge --ff-only
  feat/companion-orb-phase4 && git push origin master`.
- Python tests: 185 passed (`python -m pytest -q`)
- Node tests: 55 passed (`cd orb && npm test`)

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

## (FIXED in Phase 5) F6 locked the terminal, so the user could not chat

Phase 3 disabled the terminal Input on F6, on the assumption that the orb
would have its own text box. Phase 4.5 removed the orb text box ("terminal is
the only typing surface"). Combined: F6 → orb open → terminal locked → orb
has no text box → **no way to send a message** except the Screenshot button.
That's a real regression from the intended design. Phase 5 fixes it.

## Phase 5 — Unified chat (the fix)

Design: while the orb is open, the terminal stays usable and its messages
route through the orb server. Single writer preserved (server owns all brain
calls during the orb session).

- Terminal opens a SECOND WebSocket to the orb server on F6 (same token).
- Terminal does NOT disable its Input anymore. Enter → send
  `{type:"chat", text}` over that WS.
- Orb server processes the chat (existing orb-server chat handler) and
  broadcasts `{type:"reply", ...}` to ALL WS clients.
- Terminal receives the reply over its WS and renders it into the terminal
  transcript (RichLog). Show the existing thinking spinner while waiting;
  on arrival, render the reply text (no streaming — the WS reply is one
  object; that's fine).
- Orb receives the same reply over its WS and renders the bubble + speaks
  (existing Phase 3 code — no renderer changes needed).
- On orb close (Pop-back / Ctrl+Q in orb): terminal closes its WS and reverts
  to the local brain path (providers/gemini.py stream_chat). Reload memory
  recent buffer + history state — reuse the existing Phase 4 reload logic
  that already runs after orb close.
- Screenshot chats (orb-initiated) and proactive messages also arrive at the
  terminal over WS → terminal renders them in transcript so the user sees
  everything.
- Single-writer preserved: during orb session, only the orb server touches
  brain/history/memory. Terminal does not call providers/gemini.py while the
  orb is open.

Files likely touched:
- core/orb_launcher.py — OrbSession opens a WS client (aiohttp ClientSession);
  expose it on the session handle; close on __aexit__
- ui/chat.py — F6 no longer disables Input; send path becomes conditional
  (orb session active → send via orb WS; else → local brain); an on_ws_reply
  handler renders into transcript; on orb close, revert
- tests/test_orb_popout.py — replace "typing blocked while orb open" with
  "typing routes through orb server while orb open"
- tests/test_orb_launcher.py — WS client open/close on session enter/exit
- new test: terminal send → mocked orb server receives chat → broadcast →
  terminal transcript shows reply

Do NOT change:
- core/brain.py, providers/gemini.py, core/persona.py, JSON schema, emotions
- history / memory storage format
- orb renderer code (it already handles replies over WS; no client changes)
- the orb text box removal (Phase 4.5 stays)

## Unverified (not yet tested end-to-end with real keys)
- Real Fish Audio voice with a real voice_id (F1 field added but not verified)
- Real screenshot vision with a real screen image
- Proactive idle message (fires at all — worth one manual check)
- Settings persistence across orb sessions

## Deferred / future
- Real vine_boom audio file (user supplies at assets/sfx/)
- Future: click orb → listening pulse (colour A) → thinking (colour B) →
  speaking (existing amplitude visuals). Phase 5 unlocks this naturally:
  terminal send → orb shows "thinking" → reply → orb shows "speaking".

## Constraints (from AGENTS.md, still apply)
- No real Gemini/Fish calls in tests; FakeProvider + mocked Fish in unit tests
- No emoji in orb glyphs (text/Unicode only)
- Read model names from config.toml — never hardcode
- API keys never logged, never in config.toml, never echoed in exceptions
- pytest must stay green; node --test must stay green