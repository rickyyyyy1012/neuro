# orb: desktop companion window

An Electron window for neuro-chat's companion. In live mode it talks to `core/orb_server.py`
over a local WebSocket. In `--fake` mode it runs offline with canned replies.

## Run

The normal way is from neuro-chat: press **F6**. The terminal pauses and `core/orb_launcher.py`
does the rest:
1. Starts `python -m core.orb_server`.
2. Waits for its `ORB_READY port=… token=…` line.
3. Starts Electron with `ORB_PORT` / `ORB_TOKEN` set.

Pop-back or Ctrl+Q in the orb closes it and the terminal resumes.

```powershell
cd orb
npm install
npm test         # pure JS tests: eye math, emotions, ws backoff, audio RMS, screen selection
npm run fake     # offline: fake feed, no server (S/A/D previews, devtools)
npm start        # live mode; needs ORB_PORT/ORB_TOKEN (use F6 instead)
```

## Using it

- **Hover** the orb: click-through turns off and the action bar fades in (within 40 px of the orb).
- **Drag** the orb body to move the window; it bounces on drop and is clamped on-screen.
- **Ctrl + mouse wheel** over the orb resizes the window (200-600 px).
- **Bar** (Tab / Shift+Tab / Enter work):
  - `✎` toggles the text box (Enter sends, Esc closes the box)
  - `♪` mutes speech and sounds, stopping any current playback
  - `▣` sends a screenshot of the primary display; the text in the box is the prompt, or "Look at my screen."
  - `⏏` pop back (quits the orb, back to the terminal)
  - `⚙` settings (placeholder)
- **Keys:**
  - `Ctrl+Q` pops back. `Esc` never quits.
  - `D` toggles the dev overlay. In live mode it also shows requests today / limit and the mood, from `GET /status`.
  - `S` / `A` (fake mode): sleep-cycle and amplitude previews.
- **Connection:** a red dot on the orb's rim means the WebSocket is down. The orb retries after 1 s, 2 s, 4 s, 8 s, then every 10 s, with the same token. Sending while disconnected shows an error and keeps your text.

## Files

| file | role |
|---|---|
| `main.js` | window, click-through, drag/resize/clamp, cursor feed, `get-config`, `capture-screen` (desktopCapturer) |
| `preload.js` | `window.orbBridge`: the only API the sandboxed renderer gets |
| `renderer/eyes.js` | pure gaze/blink/breath math |
| `renderer/emotions.js` | emotion → eye shapes + glow colour |
| `renderer/orb.js` | canvas eyes, glow vars, hover bar, drag, hit-testing, send/busy/connection UI |
| `renderer/ws_client.js` | live feed: reconnecting WebSocket + `/status` polling for the overlay |
| `renderer/audio.js` | `/tts` fetch → `<audio>` → AnalyserNode → `--amp`; speechSynthesis fallback |
| `renderer/screenshot.js` | screenshot button → `captureScreen()` → chat with `image_b64` |
| `renderer/fake_feed.js` | offline feed for `--fake` |

Screenshots are opt-in: the button is the only trigger. The orb hides itself for about 120 ms
while the shot is taken.
