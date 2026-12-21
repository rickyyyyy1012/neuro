// Real feed: WebSocket client to core/orb_server.py (127.0.0.1 only).
// Pure parts (backoff, URL building, the reconnecting client) load in node for tests;
// the browser part boots only when the orb is not running with --fake.
//
// Wire format (see core/orb_server.py):
//   send  {type: "chat", text, image_b64?, image_mime?}
//         {type: "activity", last_interaction_ms, cursor_speed, orb_hovered}   (idle_feed.js)
//         {type: "screenshot", id, ok, image_b64?, image_mime?}                (answers request_screenshot)
//         {type: "settings_get"} | {type: "settings_set", theme?, muted?}
//         {type: "playback_started" | "playback_ended", id}                    (audio.js, echo guard)
//   recv  {type: "reply", id, reply, emotion, sfx, mood, source, input_source, display, speak}
//         {type: "proactive", id, reply, emotion, sfx, mood, source: "proactive", input_source, display, speak}
//         {type: "orb_state", state: "listening"|"hearing"|"thinking"|"speaking"|"idle"}
//         {type: "voice_transcript", text, input_source: "voice"}  (the terminal shows it; the orb does not)
//         {type: "idle", state} | {type: "request_screenshot", id} | {type: "settings", theme, muted}
//         {type: "error", error}
//
// Watchdog: if the server stays unreachable for GIVE_UP_MS (it exits when the terminal
// dies), the client stops retrying and the orb quits instead of lingering as an orphan.
(function (root, factory) {
  const api = factory();
  if (typeof module === "object" && module.exports) module.exports = api;
  else root.WsClient = api;
})(typeof self !== "undefined" ? self : this, function () {
  "use strict";

  const BASE_DELAY_MS = 1000;
  const MAX_DELAY_MS = 10000;
  const GIVE_UP_MS = 60000;
  const OPEN = 1;

  /** Reconnect delay for the n-th consecutive failure (0-based): 1s, 2s, 4s, 8s, then 10s. */
  function backoffDelay(attempt) {
    const n = Math.max(0, attempt | 0);
    return Math.min(MAX_DELAY_MS, BASE_DELAY_MS * Math.pow(2, n));
  }

  function buildWsUrl(port, token) {
    return `ws://127.0.0.1:${Number(port)}/ws?token=${encodeURIComponent(token)}`;
  }

  function httpBase(port) {
    return `http://127.0.0.1:${Number(port)}`;
  }

  /** URL safe to log: the token query value is replaced. */
  function redactUrl(url) {
    return String(url).replace(/([?&]token=)[^&]*/i, "$1***");
  }

  /**
   * A WebSocket that reconnects with backoff, always to the same URL (same token).
   * opts: {url, WebSocketImpl, setTimer, clearTimer, onMessage(obj), onState(state, info),
   *        giveUpMs?, now?() -> ms, onGiveUp?()}
   * state: "connecting" | "open" | "closed"
   * With giveUpMs > 0: once the connection has been down (or never up) for giveUpMs, the
   * next failed attempt stops the client and calls onGiveUp() instead of retrying.
   */
  function createClient(opts) {
    const WS = opts.WebSocketImpl;
    const setTimer = opts.setTimer || setTimeout;
    const clearTimer = opts.clearTimer || clearTimeout;
    const onMessage = opts.onMessage || function () {};
    const onState = opts.onState || function () {};
    const giveUpMs = Number(opts.giveUpMs) || 0;
    const now = opts.now || Date.now;
    const onGiveUp = opts.onGiveUp || function () {};

    let ws = null;
    let attempt = 0;
    let timer = null;
    let stopped = false;
    let state = "closed";
    let downSince = null; // when the connection was last lost (or start() if never open)

    function setState(next, info) {
      state = next;
      onState(next, info || {});
    }

    function connect() {
      timer = null;
      if (stopped) return;
      setState("connecting", { attempt });
      const sock = new WS(opts.url);
      ws = sock;
      sock.onopen = function () {
        if (ws !== sock) return;
        attempt = 0;
        downSince = null;
        setState("open");
      };
      sock.onmessage = function (ev) {
        let data;
        try {
          data = JSON.parse(ev.data);
        } catch (_) {
          return;
        }
        if (data && typeof data === "object") onMessage(data);
      };
      sock.onerror = function () {
        /* a close event always follows */
      };
      sock.onclose = function () {
        if (ws !== sock) return;
        ws = null;
        if (stopped) {
          setState("closed", { stopped: true });
          return;
        }
        if (downSince == null) downSince = now();
        if (giveUpMs > 0 && now() - downSince >= giveUpMs) {
          stopped = true;
          setState("closed", { gaveUp: true });
          onGiveUp();
          return;
        }
        const delay = backoffDelay(attempt);
        attempt += 1;
        setState("closed", { retryInMs: delay });
        timer = setTimer(connect, delay);
      };
    }

    return {
      start() {
        stopped = false;
        if (downSince == null && state !== "open") downSince = now();
        if (!ws && !timer) connect();
      },
      stop() {
        stopped = true;
        if (timer) clearTimer(timer);
        timer = null;
        if (ws) ws.close();
      },
      send(obj) {
        if (!ws || ws.readyState !== OPEN) return false;
        ws.send(JSON.stringify(obj));
        return true;
      },
      get state() {
        return state;
      },
      get attempt() {
        return attempt;
      },
    };
  }

  // ------------------------------------------------------------- browser

  const ERROR_TEXT = {
    busy: "Hang on, still thinking about the last one.",
    image_too_large: "That screenshot is too big to send.",
    invalid_image: "That image didn't come through.",
    unsupported_image_mime: "I can't read that image type.",
    GeminiRateLimitError: "I'm out of breath (rate limited). Try again in a bit.",
    MissingAPIKeyError: "No Gemini key set up yet.",
  };

  function errorText(code) {
    return ERROR_TEXT[code] || `Something went wrong (${code}).`;
  }

  /**
   * Route one server message. deps: {UI, dispatch(detail), setBusy(bool), send(obj) -> bool,
   * captureScreen() -> Promise<{ok, base64, mime}>, panel?}. Returns a promise for
   * request_screenshot (resolves once the answer was sent), else undefined.
   */
  function routeMessage(msg, deps) {
    const UI = deps.UI;
    switch (msg && msg.type) {
      case "reply":
        deps.setBusy(false);
        deps.dispatch(msg);
        return undefined;
      case "proactive":
        deps.dispatch(msg); // unprompted: no busy state, styled by orb.js
        return undefined;
      case "error":
        deps.setBusy(false);
        UI.showError(errorText(msg.error));
        return undefined;
      case "idle":
        UI.setSleep(msg.state);
        return undefined;
      case "orb_state":
        if (UI.setOrbState) UI.setOrbState(msg.state);
        return undefined;
      case "voice_transcript":
        return undefined; // shown in the terminal; the orb answers with its reply
      case "settings":
        UI.setTheme(msg.theme);
        UI.setMuted(Boolean(msg.muted), { persist: false });
        if (deps.panel) deps.panel.sync({ theme: msg.theme, muted: Boolean(msg.muted) });
        return undefined;
      case "request_screenshot":
        return answerScreenshot(msg.id, deps);
      default:
        return undefined;
    }
  }

  async function answerScreenshot(id, deps) {
    let shot = null;
    try {
      shot = deps.captureScreen ? await deps.captureScreen() : null;
    } catch (_) {
      shot = null;
    }
    if (shot && shot.ok) {
      deps.send({ type: "screenshot", id, ok: true, image_b64: shot.base64, image_mime: shot.mime || "image/png" });
    } else {
      deps.send({ type: "screenshot", id, ok: false });
    }
  }

  async function boot() {
    const UI = window.OrbUI;
    const bridge = window.orbBridge;
    const cfg = bridge ? await bridge.getConfig() : { fake: true };
    if (cfg.fake) return; // fake_feed.js is active instead

    if (!cfg.port || !cfg.token) {
      console.error("[orb] ORB_PORT / ORB_TOKEN not set. Launch with F6 from neuro-chat, or `npm run fake`.");
      UI.setConnection("closed");
      UI.setFeed({ send: () => ({ ok: false, error: "Not connected: start the orb from neuro-chat (F6)." }) });
      return;
    }

    const url = buildWsUrl(cfg.port, cfg.token);
    const base = httpBase(cfg.port);
    console.log("[orb] ws url", redactUrl(url));
    let busyTimer = null;

    function setBusy(b) {
      clearTimeout(busyTimer);
      UI.setBusy(b);
      if (b) busyTimer = setTimeout(() => UI.setBusy(false), 60000); // never stuck
    }

    const panel = window.OrbSettingsPanel || null;
    const deps = {
      UI,
      panel,
      setBusy,
      dispatch: (detail) => window.dispatchEvent(new CustomEvent("orb:message", { detail })),
      send: (obj) => client.send(obj),
      captureScreen: () => bridge.captureScreen(),
    };

    const client = createClient({
      url,
      WebSocketImpl: window.WebSocket,
      giveUpMs: GIVE_UP_MS,
      onGiveUp() {
        console.warn("[orb] server unreachable for 60 s: quitting");
        bridge.popback();
      },
      onState(state, info) {
        console.log("[orb] ws", state, info.retryInMs ? `(retry in ${info.retryInMs} ms)` : "");
        UI.setConnection(state);
        if (state === "closed") setBusy(false);
        if (state === "open") client.send({ type: "settings_get" });
      },
      onMessage(msg) {
        routeMessage(msg, deps);
      },
    });

    // Settings persist through the server into config.toml [orb].
    if (panel) panel.setStore({ save: (values) => client.send(Object.assign({ type: "settings_set" }, values)) });
    window.addEventListener("orb:mute", (e) => {
      const d = e.detail || {};
      if (d.persist !== false) client.send({ type: "settings_set", muted: Boolean(d.muted) });
    });

    // Idle/activity feed for the server's proactive scheduler.
    if (window.OrbIdleFeed) window.OrbIdleFeed.start({ send: (m) => client.send(m), engaged: () => UI.engaged });

    UI.setFeed({
      send(msg) {
        if (client.state !== "open") return { ok: false, error: "Not connected to neuro: reconnecting…" };
        const payload = { type: "chat", text: msg.text || "" };
        if (msg.image_b64) {
          payload.image_b64 = msg.image_b64;
          payload.image_mime = msg.image_mime || "image/png";
        }
        if (!client.send(payload)) return { ok: false, error: "Not connected to neuro: reconnecting…" };
        setBusy(true);
        return { ok: true };
      },
    });

    // TTS player gets the same server + token.
    if (window.OrbAudio) {
      window.OrbAudio.init({
        base,
        token: cfg.token,
        notify: (type, id) => client.send({ type, id }), // playback_started / playback_ended
      });
    }

    // D: dev overlay with live quota + mood from GET /status.
    let statusTimer = null;
    async function pollStatus() {
      try {
        const r = await fetch(`${base}/status?token=${encodeURIComponent(cfg.token)}`);
        const s = await r.json();
        const mood = s.mood || {};
        UI.setDevInfo(
          `requests ${s.ok_count} / ${s.daily_limit}\n` +
            `mood    e ${Number(mood.energy).toFixed(2)} m ${Number(mood.mischief).toFixed(2)}`
        );
      } catch (e) {
        UI.setDevInfo(`status  unavailable`);
      }
    }
    window.addEventListener("keydown", (e) => {
      if (e.ctrlKey || e.altKey || e.metaKey || e.repeat) return;
      if (e.key.toLowerCase() !== "d") return;
      const on = UI.toggleDev();
      clearInterval(statusTimer);
      if (on) {
        pollStatus();
        statusTimer = setInterval(pollStatus, 5000);
      }
    });

    client.start();
  }

  if (typeof window !== "undefined" && typeof document !== "undefined") {
    window.addEventListener("DOMContentLoaded", () => {
      boot().catch((e) => console.error("[orb] ws boot failed", e));
    });
  }

  return {
    backoffDelay, buildWsUrl, httpBase, redactUrl, createClient, errorText, routeMessage,
    BASE_DELAY_MS, MAX_DELAY_MS, GIVE_UP_MS,
  };
});
