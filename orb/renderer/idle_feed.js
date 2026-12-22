// Idle/activity feed: tells core/companion_service.py how recently the user did anything, so the
// server can drive IdleController (awake/sleepy/asleep) and hold back proactive turns while
// the user is using the orb. One small WS message every INTERVAL_MS, nothing else.
//
//   send {type: "activity", last_interaction_ms, cursor_speed, orb_hovered}
//     last_interaction_ms  ms since the cursor last moved (anywhere on screen) or the orb was used
//     cursor_speed         smoothed px/s, 0 once the cursor has been still for STILL_MS
//     orb_hovered          the orb, its bar, text box or settings panel is in use
(function (root, factory) {
  const api = factory();
  if (typeof module === "object" && module.exports) module.exports = api;
  else root.OrbIdleFeed = api;
})(typeof self !== "undefined" ? self : this, function () {
  "use strict";

  const INTERVAL_MS = 5000;
  const STILL_MS = 600;
  const MIN_MOVE_PX = 2; // jitter below this is not "the user is here"

  /** opts: {send(msg) -> bool, now?() -> ms, intervalMs?} */
  function createActivityFeed(opts) {
    const now = opts.now || Date.now;
    const intervalMs = opts.intervalMs || INTERVAL_MS;
    let lastInteractionAt = now();
    let lastCursorAt = -Infinity;
    let lastPos = null;
    let speed = 0;
    let lastSentAt = -Infinity;

    function noteCursor(x, y, t) {
      const at = t == null ? now() : t;
      if (lastPos && Number.isFinite(x) && Number.isFinite(y)) {
        const d = Math.hypot(x - lastPos.x, y - lastPos.y);
        if (d > 0) {
          const inst = (d / Math.max(1, at - lastPos.t)) * 1000;
          speed = speed * 0.6 + inst * 0.4;
          lastCursorAt = at;
          if (d >= MIN_MOVE_PX) lastInteractionAt = at;
        }
      }
      lastPos = { x, y, t: at };
    }

    function noteInteraction(t) {
      lastInteractionAt = t == null ? now() : t;
    }

    function snapshot(t, hovered) {
      const at = t == null ? now() : t;
      return {
        type: "activity",
        last_interaction_ms: Math.max(0, Math.round(at - lastInteractionAt)),
        cursor_speed: at - lastCursorAt > STILL_MS ? 0 : Math.round(speed),
        orb_hovered: Boolean(hovered),
      };
    }

    /** Send a snapshot if INTERVAL_MS passed since the last one that went out. */
    function tick(t, hovered) {
      const at = t == null ? now() : t;
      if (at - lastSentAt < intervalMs) return null;
      const msg = snapshot(at, hovered);
      if (opts.send(msg) === false) return null; // not connected: try again next tick
      lastSentAt = at;
      return msg;
    }

    return { noteCursor, noteInteraction, snapshot, tick };
  }

  // ------------------------------------------------------------- browser

  let timer = null;

  /** Start the feed in the orb page. opts: {send(msg) -> bool, engaged() -> bool} */
  function start(opts) {
    stop();
    const feed = createActivityFeed({ send: opts.send });
    const bridge = window.orbBridge;
    if (bridge && bridge.onCursor) bridge.onCursor((p) => feed.noteCursor(p.x, p.y));
    const touch = () => feed.noteInteraction();
    window.addEventListener("keydown", touch);
    window.addEventListener("pointerdown", touch);
    window.addEventListener("orb:send", touch);
    timer = setInterval(() => feed.tick(undefined, opts.engaged ? opts.engaged() : false), 1000);
    return feed;
  }

  function stop() {
    if (timer) clearInterval(timer);
    timer = null;
  }

  return { createActivityFeed, start, stop, INTERVAL_MS, STILL_MS, MIN_MOVE_PX };
});
