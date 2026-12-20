// Real feed: WebSocket client to core/orb_server.py (127.0.0.1 only).
// Pure parts (backoff, URL building, the reconnecting client) load in node for tests;
// the browser part boots only when the orb is not running with --fake.
//
// Wire format:
//   send  {type: "chat", text, image_b64?, image_mime?}
//   recv  {type: "reply", id, reply, emotion, sfx, mood, source} | {type: "error", error}
(function (root, factory) {
  const api = factory();
  if (typeof module === "object" && module.exports) module.exports = api;
  else root.WsClient = api;
})(typeof self !== "undefined" ? self : this, function () {
  "use strict";

  const BASE_DELAY_MS = 1000;
  const MAX_DELAY_MS = 10000;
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
   * opts: {url, WebSocketImpl, setTimer, clearTimer, onMessage(obj), onState(state, info)}
   * state: "connecting" | "open" | "closed"
   */
  function createClient(opts) {
    const WS = opts.WebSocketImpl;
    const setTimer = opts.setTimer || setTimeout;
    const clearTimer = opts.clearTimer || clearTimeout;
    const onMessage = opts.onMessage || function () {};
    const onState = opts.onState || function () {};

    let ws = null;
    let attempt = 0;
    let timer = null;
    let stopped = false;
    let state = "closed";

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
        const delay = backoffDelay(attempt);
        attempt += 1;
        setState("closed", { retryInMs: delay });
        timer = setTimer(connect, delay);
      };
    }

    return {
      start() {
        stopped = false;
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

    const client = createClient({
      url,
      WebSocketImpl: window.WebSocket,
      onState(state, info) {
        console.log("[orb] ws", state, info.retryInMs ? `(retry in ${info.retryInMs} ms)` : "");
        UI.setConnection(state);
        if (state === "closed") setBusy(false);
      },
      onMessage(msg) {
        if (msg.type === "reply") {
          setBusy(false);
          window.dispatchEvent(new CustomEvent("orb:message", { detail: msg }));
        } else if (msg.type === "error") {
          setBusy(false);
          UI.showError(errorText(msg.error));
        }
      },
    });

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
    if (window.OrbAudio) window.OrbAudio.init({ base, token: cfg.token });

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
      if (UI.isTyping() || e.ctrlKey || e.altKey || e.metaKey || e.repeat) return;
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

  return { backoffDelay, buildWsUrl, httpBase, redactUrl, createClient, errorText, BASE_DELAY_MS, MAX_DELAY_MS };
});
