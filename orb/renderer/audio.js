// TTS playback with amplitude-driven visuals.
// Pure helpers (rms, normalizeAmp, ema, stripCues, stripEmoji) load in node for tests; the
// browser player (window.OrbAudio) is initialised by ws_client.js with the server URL + token.
(function (root, factory) {
  const api = factory();
  if (typeof module === "object" && module.exports) module.exports = api;
  else root.OrbAudio = api;
})(typeof self !== "undefined" ? self : this, function () {
  "use strict";

  const FFT_SIZE = 256;
  const GAIN = 3; // speech RMS sits around 0.05-0.3; this maps it to a lively 0..1
  const NOISE_GATE = 0.015;
  const EMA_ALPHA = 0.35;
  const RAMP_DOWN_MS = 200;

  /** RMS of 8-bit time-domain samples (128 = silence), in 0..1. */
  function rms(buf) {
    if (!buf || !buf.length) return 0;
    let sum = 0;
    for (let i = 0; i < buf.length; i++) {
      const v = (buf[i] - 128) / 128;
      sum += v * v;
    }
    return Math.sqrt(sum / buf.length);
  }

  /** RMS -> visual amplitude 0..1 (noise-gated, gained, clamped). */
  function normalizeAmp(r, gain) {
    if (!(r > NOISE_GATE)) return 0;
    return Math.min(1, r * (gain == null ? GAIN : gain));
  }

  /** Exponential moving average step. */
  function ema(prev, next, alpha) {
    const a = alpha == null ? EMA_ALPHA : alpha;
    return prev + (next - prev) * a;
  }

  /** "hello \u{1F44B} world" -> "hello world" (same ranges as core/emoji.py; the system voice reads emoji names). */
  function stripEmoji(text) {
    const s = String(text || "");
    const out = s.replace(
      /[^\w\s#*]\uFE0F|[\u{1F000}-\u{1FAFF}\u2600-\u27BF\u2B00-\u2BFF\u231A\u231B\u23E9-\u23FA\uFE0E\uFE0F\u200D\u20E3\u{E0020}-\u{E007F}]/gu,
      "",
    );
    if (out === s) return s;
    return out.replace(/[ \t]{2,}/g, " ").replace(/[ \t]+([.,!?;:\u2026])/g, "$1").trim();
  }

  /** "[sigh] fine." -> "fine." (inline cues are for Fish Audio, not the system voice). */
  function stripCues(text) {
    return String(text || "").replace(/\[[^\]]{1,24}\]/g, "").replace(/\s{2,}/g, " ").trim();
  }

  /**
   * Reports playback to the server (echo guard: the mic is paused while the orb talks).
   * notify(type, id) with type "playback_started" | "playback_ended". Each started id is
   * ended exactly once, also when playback is interrupted or fails midway.
   */
  function createPlaybackTracker(notify) {
    let current = null;
    return {
      started(id) {
        if (current != null && current !== id) notify("playback_ended", current);
        if (current === id) return;
        current = id;
        notify("playback_started", id);
      },
      ended(id) {
        if (current == null || (id != null && id !== current)) return;
        const done = current;
        current = null;
        notify("playback_ended", done);
      },
      interrupt() {
        this.ended(null);
      },
      get current() {
        return current;
      },
    };
  }

  // ------------------------------------------------------------- browser player

  const P = {
    base: null,
    token: null,
    ctx: null,
    ctrl: null, // AbortController of the in-flight /tts fetch
    audio: null,
    url: null,
    src: null,
    analyser: null,
    raf: 0,
    amp: 0,
    fallbackTimer: 0,
    seq: 0,
    playback: createPlaybackTracker(function () {}),
  };

  function UI() {
    return window.OrbUI;
  }

  function setAmp(v) {
    P.amp = v;
    UI().setAmp(v);
  }

  function cleanupNodes() {
    cancelAnimationFrame(P.raf);
    P.raf = 0;
    try {
      if (P.src) P.src.disconnect();
      if (P.analyser) P.analyser.disconnect();
    } catch (_) {
      /* already disconnected */
    }
    P.src = null;
    P.analyser = null;
    if (P.audio) {
      P.audio.onended = null;
      P.audio.onerror = null;
    }
    P.audio = null;
    if (P.url) URL.revokeObjectURL(P.url);
    P.url = null;
  }

  function rampDown() {
    const start = performance.now();
    const from = P.amp;
    cancelAnimationFrame(P.raf);
    const step = (now) => {
      const t = Math.min(1, (now - start) / RAMP_DOWN_MS);
      setAmp(from * (1 - t));
      if (t < 1) P.raf = requestAnimationFrame(step);
    };
    P.raf = requestAnimationFrame(step);
  }

  /** Interrupt: stop audio, abort the fetch, cancel speech, amp -> 0. */
  function stop() {
    P.seq += 1;
    if (P.ctrl) P.ctrl.abort();
    P.ctrl = null;
    if (P.audio) {
      P.audio.pause();
      try {
        P.audio.currentTime = 0;
      } catch (_) {
        /* not seekable yet */
      }
    }
    cleanupNodes();
    clearInterval(P.fallbackTimer);
    if (window.speechSynthesis) window.speechSynthesis.cancel();
    P.playback.interrupt();
    setAmp(0);
  }

  function meter() {
    if (!P.analyser) return;
    const buf = new Uint8Array(P.analyser.fftSize);
    P.analyser.getByteTimeDomainData(buf);
    setAmp(ema(P.amp, normalizeAmp(rms(buf))));
    P.raf = requestAnimationFrame(meter);
  }

  function speakFallback(text, seq, id) {
    const spoken = stripEmoji(stripCues(text));
    if (!spoken || !window.speechSynthesis || seq !== P.seq) return;
    const u = new SpeechSynthesisUtterance(spoken);
    const t0 = performance.now();
    u.onstart = () => {
      P.playback.started(id);
      // No analyser for the system voice: a gentle synthetic pulse instead.
      clearInterval(P.fallbackTimer);
      P.fallbackTimer = setInterval(() => {
        const t = (performance.now() - t0) / 1000;
        setAmp(0.25 + 0.2 * Math.abs(Math.sin(t * 7)));
      }, 33);
    };
    u.onend = u.onerror = () => {
      clearInterval(P.fallbackTimer);
      P.playback.ended(id);
      rampDown();
    };
    window.speechSynthesis.speak(u);
  }

  async function play(msg) {
    stop();
    const seq = P.seq;
    if (!P.base || !msg || !msg.id || UI().muted) return;
    const ctrl = new AbortController();
    P.ctrl = ctrl;
    try {
      const url = `${P.base}/tts/${encodeURIComponent(msg.id)}?token=${encodeURIComponent(P.token)}`;
      const res = await fetch(url, { signal: ctrl.signal });
      if (!res.ok) throw new Error(`/tts HTTP ${res.status}`);
      const blob = await res.blob();
      if (seq !== P.seq) return; // interrupted while downloading
      P.ctrl = null;

      P.url = URL.createObjectURL(blob);
      const audio = new Audio(P.url);
      P.audio = audio;
      P.ctx = P.ctx || new AudioContext();
      if (P.ctx.state === "suspended") await P.ctx.resume();
      P.src = P.ctx.createMediaElementSource(audio);
      P.analyser = P.ctx.createAnalyser();
      P.analyser.fftSize = FFT_SIZE;
      P.src.connect(P.analyser);
      P.analyser.connect(P.ctx.destination);
      audio.onended = () => {
        if (seq !== P.seq) return;
        cleanupNodes();
        P.playback.ended(msg.id);
        rampDown();
      };
      await audio.play();
      P.playback.started(msg.id);
      meter();
    } catch (err) {
      if (err && err.name === "AbortError") return;
      if (seq !== P.seq) return;
      cleanupNodes();
      P.playback.ended(msg.id); // if it failed mid-play; no-op otherwise
      console.warn("[orb] TTS unavailable, falling back to speechSynthesis:", err && err.message);
      speakFallback(msg.reply, seq, msg.id);
    }
  }

  function init(opts) {
    P.base = opts.base;
    P.token = opts.token;
    if (opts.notify) P.playback = createPlaybackTracker(opts.notify);
    window.addEventListener("orb:message", (e) => {
      const m = e.detail || {};
      if (window.OrbMessages.isSpoken(m)) play(m); // text is shown by orb.js independently
    });
    window.addEventListener("orb:send", stop); // a new message interrupts speech
    window.addEventListener("orb:mute", stop); // muting (or unmuting) stops playback
  }

  return {
    rms, normalizeAmp, ema, stripCues, stripEmoji, createPlaybackTracker, init, stop, play,
    FFT_SIZE, GAIN, NOISE_GATE, RAMP_DOWN_MS,
  };
});
