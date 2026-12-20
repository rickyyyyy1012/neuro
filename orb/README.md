# orb: desktop companion window (Phase 2)

An Electron shell that renders and animates the companion orb against a **fake local feed**.
It is not wired to the Python brain yet and makes no network or API calls.

## Run

```powershell
cd orb
npm install
npm test        # eye math + emotion table, plain node (node --test test/)
npm start       # the orb
npm run dev     # same, with detached devtools and the D overlay enabled
```

Run `npm start` from a normal Windows Terminal tab.

## Using it

- **Hover** the orb: click-through turns off and the action bar fades in (within 40 px of the orb).
- **Drag** the orb body to move the window; it bounces on drop and is clamped on-screen.
- **Ctrl + mouse wheel** over the orb resizes the window (200-600 px).
- **Bar** (Tab / Shift+Tab / Enter work):
  - `✎` toggles the text box (Enter sends, Esc closes)
  - `♪` mutes sounds
  - `▣` screenshot (placeholder)
  - `⏏` pop back (quits the orb)
  - `⚙` settings (placeholder)
- **Keys** (orb window focused, not while typing):
  - `S` sleep-cycle preview (awake → sleepy → asleep after 2.5 s; S again wakes)
  - `A` ramps `--amp` 0 → 1 over 2 s
  - `D` dev overlay (`npm run dev` only)
- Each message you send gets a canned reply. Replies rotate through all 7 emotions:
  neutral, happy, smug, annoyed, surprised, thinking, sleepy.

## Files

| file | role |
|---|---|
| `main.js` | transparent, frameless, always-on-top window; click-through toggling; drag/resize/clamp; global cursor feed |
| `preload.js` | `window.orbBridge`: the only API the sandboxed renderer gets |
| `renderer/eyes.js` | pure gaze/blink/breath math (no DOM), shared with tests |
| `renderer/emotions.js` | emotion → eye-shape parameters + interpolation |
| `renderer/orb.js` | canvas eyes, glow vars, hover bar, drag, hit-testing, WebAudio pop/blip |
| `renderer/fake_feed.js` | canned replies + S/A/D hotkeys (Phase 3 swaps this for the WebSocket client) |

Messages use DOM events, so Phase 3 only replaces `fake_feed.js`:
- `window` `orb:send` `{text}` is fired when the user presses Enter.
- `window` `orb:message` `{type: "reply", reply, emotion, sfx}` is what the orb reacts to.

`sfx: "vine_boom"` plays a synthesized low boom until a user-supplied `assets/sfx/vine_boom` file is wired up.
