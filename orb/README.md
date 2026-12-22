# orb: desktop companion window

An Electron window for neuro-chat's companion. In live mode it talks to `core/companion_service.py`
over a local WebSocket. In `--fake` mode it runs offline with canned replies.

## Run

The normal way is from neuro-chat: press **F6**. `core/orb_launcher.py` does the rest:
1. If the always-on companion service is running, uses it. Otherwise starts
   `python -m core.companion_service --shutdown-on-last-client` and waits for its
   `ORB_READY port=… token=…` line.
2. Starts Electron with `ORB_PORT` / `ORB_TOKEN` set.

Pop-back or Ctrl+Q in the orb closes it. An always-on service keeps running.

```powershell
cd orb
npm install
npm test         # pure JS tests: eye math, emotions, ws backoff/give-up, audio RMS, screen selection,
                 # activity feed, settings keys, message routing
npm run fake     # offline: fake feed, no server (S/A/D previews, devtools)
npm start        # live mode; needs ORB_PORT/ORB_TOKEN (use F6 instead)
```

## Using it

- **Hover** the orb: click-through turns off and the action bar fades in (within 40 px of the orb).
- **Drag** the orb body to move the window; it bounces on drop and is clamped on-screen.
- **Ctrl + mouse wheel** over the orb resizes the window (200-600 px).
- **Bar** (Tab / Shift+Tab / Enter work):
  - `♪` mutes speech and sounds, stopping any current playback
  - `▣` sends a screenshot of the primary display with the prompt "Look at my screen."
    (the orb has no text box: type to neuro in the terminal; this button is the orb's only chat)
  - `⏏` pop back (quits the orb, back to the terminal)
  - `⚙` settings panel: theme (midnight / mono / amber), voice mute, orb size reset.
    Up/Down or Tab move, Enter/Space change, Left/Right cycle the theme, Esc closes.
    Saved to `config.toml` `[orb]` through the server. Everything else is in the terminal (F1).
- **Keys:**
  - `Ctrl+Q` pops back. `Esc` never quits.
  - `D` toggles the dev overlay. In live mode it also shows requests today / limit and the mood, from `GET /status`.
  - `S` / `A` (fake mode): sleep-cycle and amplitude previews.
- **Connection:** a red dot on the orb's rim means the WebSocket is down. The orb retries after 1 s, 2 s, 4 s, 8 s, then every 10 s, with the same token. A screenshot sent while disconnected shows an error. If the server stays unreachable for 60 s, the orb quits by itself.
- **Proactive messages:** the server sometimes speaks first while you are around but not using the orb. These show with a soft double glow pulse and a dashed, italic bubble. The orb sleeps (and stays quiet) after `[idle] asleep_after_s` of no cursor movement.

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
| `renderer/idle_feed.js` | `{type: "activity"}` to the server every 5 s (idle state + proactive gating) |
| `renderer/settings_panel.js` | keyboard-first settings panel; pure key model is unit-tested |

Screenshots are opt-in: the button is the only manual trigger. The one automatic path is the
screen check-in, which exists only with `[idle] screen_checkin = true` (off by default); the server
then sends `request_screenshot` and the renderer answers. The orb hides itself for about 120 ms
while a shot is taken.
