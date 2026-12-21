// Orb renderer: eyes on a canvas, glow via CSS vars, hover bar, drag, hit-testing.
// Talks to main.js only through window.orbBridge (preload). Messages arrive as DOM events:
//   window "orb:message"  detail {type: "reply", id?, reply, emotion, sfx, mood?, source?}
//                         (ws_client.js, or fake_feed.js with --fake)
//   window "orb:send"     detail {text, image}   fired after a message is handed to the feed
//   window "orb:mute"     detail {muted}         fired when Mute is toggled
// A feed registers with OrbUI.setFeed({send(msg) -> {ok, error?}}).
(function () {
  "use strict";

  const Eyes = window.Eyes;
  const Emotions = window.Emotions;
  const States = window.OrbStates;
  const bridge = window.orbBridge || {
    // Allows opening index.html in a plain browser for layout checks.
    setOver() {}, dragStart() {}, move() {}, dragEnd() {}, resize() {}, popback() {},
    isDev: () => Promise.resolve(true), onCursor: () => () => {},
    getConfig: () => Promise.resolve({ fake: true, dev: true }),
  };

  const root = document.documentElement;
  const orbWrap = document.getElementById("orb-wrap");
  const orbEl = document.getElementById("orb");
  const canvas = document.getElementById("eyes");
  const ctx = canvas.getContext("2d");
  const off = document.createElement("canvas"); // eye shapes, then drawn once with glow
  const offCtx = off.getContext("2d");
  const bar = document.getElementById("bar");
  const bubble = document.getElementById("bubble");
  const dev = document.getElementById("dev");
  const conn = document.getElementById("conn");
  const chip = document.getElementById("chip");
  const glowEl = document.getElementById("glow");
  const panel = document.getElementById("settings");
  const btn = {
    mute: document.getElementById("btn-mute"),
    shot: document.getElementById("btn-shot"),
    popback: document.getElementById("btn-popback"),
    settings: document.getElementById("btn-settings"),
  };

  const NEAR_PX = 40; // hover bar appears within this distance of the orb edge
  const CURIOUS_SPEED = 1800; // px/s
  const CURIOUS_RANGE = 5; // orb radii
  const DRAG_THRESHOLD = 3; // px before a press becomes a drag
  const rand = (a, b) => a + Math.random() * (b - a);

  // ----------------------------------------------------------------- state

  const S = {
    dpr: 1,
    orb: { cx: 0, cy: 0, r: 60 },
    cursor: { x: NaN, y: NaN, t: 0 },
    cursorMovedAt: performance.now(),
    speed: 0,
    gaze: { x: 0, y: 0 }, // smoothed normalised gaze
    drift: { x: 0, y: 0 },
    nextDriftAt: performance.now() + rand(2000, 5000),
    snapUntil: 0,
    lastHopAt: 0,
    // emotion transition
    emotion: "neutral",
    emoFrom: Emotions.get("neutral"),
    emoTo: Emotions.get("neutral"),
    emoStart: 0,
    // blink
    blinkStart: -1e9,
    blinkDur: 120,
    nextBlinkAt: performance.now() + rand(3000, 7000),
    // sleep: "awake" | "sleepy" | "asleep"
    sleep: "awake",
    sleepLevel: 0, // smoothed 0 awake .. 1 sleepy .. 2 asleep
    glowMult: 1,
    // audio stand-in
    amp: 0,
    ampAnim: null,
    // ui
    over: false,
    barShown: false,
    dragging: false,
    press: null,
    muted: false,
    devOn: false,
    devInfo: "",
    busy: false,
    connection: "init", // "init" | "connecting" | "open" | "closed"
    feed: null,
    devAllowed: false,
    fps: 0,
    // voice-state visuals (states.js): mixed toward the target each frame
    orbState: "idle",
    stateVis: States.mix(States.get("idle"), States.get("idle"), 0),
    stateFrame: null,
    stateT0: performance.now(),
    pulseOverride: null, // capture harness: fixed pulse level 0..1
  };

  // ------------------------------------------------------------- geometry

  function layout() {
    S.dpr = window.devicePixelRatio || 1;
    const rect = orbEl.getBoundingClientRect();
    S.orb = { cx: rect.left + rect.width / 2, cy: rect.top + rect.height / 2, r: rect.width / 2 };
    canvas.width = Math.max(1, Math.round(rect.width * S.dpr));
    canvas.height = Math.max(1, Math.round(rect.height * S.dpr));
    off.width = canvas.width;
    off.height = canvas.height;
  }

  function inRect(x, y, el, pad) {
    const r = el.getBoundingClientRect();
    if (!r.width || !r.height) return false;
    const p = pad || 0;
    return x >= r.left - p && x <= r.right + p && y >= r.top - p && y <= r.bottom + p;
  }

  function barVisible() {
    return S.barShown || bar.matches(":focus-within");
  }

  /** Hit-test the cursor (client coords) and update click-through + hover bar. */
  function hitTest(x, y) {
    if (!Number.isFinite(x) || !Number.isFinite(y)) return;
    const d = Math.hypot(x - S.orb.cx, y - S.orb.cy);
    const overOrb = d <= S.orb.r;
    const overBar = barVisible() && inRect(x, y, bar, 2);
    const overPanel = panelOpen() && inRect(x, y, panel, 2);
    const near = d <= S.orb.r + NEAR_PX;

    setBar(near || overBar || panelOpen());
    setOver(S.dragging || overOrb || overBar || overPanel);
  }

  function panelOpen() {
    return Boolean(panel && panel.classList.contains("open"));
  }

  function setOver(over) {
    if (over === S.over) return;
    S.over = over;
    bridge.setOver(over);
  }

  function setBar(show) {
    if (show === S.barShown) return;
    S.barShown = show;
    bar.classList.toggle("show", show);
  }

  // --------------------------------------------------------------- cursor

  function onCursor(x, y, t) {
    const now = t || performance.now();
    const prev = S.cursor;
    if (Number.isFinite(prev.x)) {
      const dt = Math.max(1, now - prev.t);
      const inst = (Math.hypot(x - prev.x, y - prev.y) / dt) * 1000;
      S.speed = S.speed * 0.6 + inst * 0.4;
      if (x !== prev.x || y !== prev.y) S.cursorMovedAt = now;
    }
    S.cursor = { x, y, t: now };
    hitTest(x, y);
    maybeCurious(now);
  }

  function maybeCurious(now) {
    if (S.sleep === "asleep" || S.dragging) return;
    const d = Math.hypot(S.cursor.x - S.orb.cx, S.cursor.y - S.orb.cy);
    if (S.speed < CURIOUS_SPEED || d > S.orb.r * CURIOUS_RANGE || now - S.lastHopAt < 900) return;
    S.lastHopAt = now;
    S.snapUntil = now + 160;
    S.drift = { x: 0, y: 0 };
    restartAnimation(orbWrap, "hop");
  }

  function restartAnimation(el, cls) {
    el.classList.remove("hop", "settle");
    void el.offsetWidth; // reflow so the animation restarts
    el.classList.add(cls);
  }

  orbWrap.addEventListener("animationend", () => orbWrap.classList.remove("hop", "settle"));

  // Forwarded mouse moves (work while the window is click-through).
  window.addEventListener("mousemove", (e) => onCursor(e.clientX, e.clientY, performance.now()));
  document.addEventListener("mouseleave", () => {
    if (!S.dragging) setOver(false);
  });
  // Global cursor from main.js (eyes follow the cursor anywhere on screen).
  bridge.onCursor((p) => onCursor(p.x, p.y, performance.now()));

  // ----------------------------------------------------------------- drag

  orbEl.addEventListener("pointerdown", (e) => {
    if (e.button !== 0) return;
    orbEl.setPointerCapture(e.pointerId);
    S.press = { x: e.screenX, y: e.screenY, id: e.pointerId };
  });

  orbEl.addEventListener("pointermove", (e) => {
    if (!S.press) return;
    if (!S.dragging) {
      if (Math.hypot(e.screenX - S.press.x, e.screenY - S.press.y) < DRAG_THRESHOLD) return;
      S.dragging = true;
      orbEl.classList.add("dragging");
      setOver(true);
      bridge.dragStart();
    }
    bridge.move();
  });

  function endPress(e) {
    if (!S.press) return;
    if (orbEl.hasPointerCapture(e.pointerId)) orbEl.releasePointerCapture(e.pointerId);
    const wasDrag = S.dragging;
    S.press = null;
    S.dragging = false;
    orbEl.classList.remove("dragging");
    if (wasDrag) {
      const r = orbEl.getBoundingClientRect();
      bridge.dragEnd({ x: r.left, y: r.top, width: r.width, height: r.height });
      restartAnimation(orbWrap, "settle");
    } else {
      startBlink(performance.now()); // a poke
    }
  }
  orbEl.addEventListener("pointerup", endPress);
  orbEl.addEventListener("pointercancel", endPress);

  // Ctrl + wheel over the orb resizes the window (200..600 px).
  orbEl.addEventListener("wheel", (e) => {
    if (!e.ctrlKey) return;
    e.preventDefault();
    bridge.resize(e.deltaY < 0 ? 20 : -20);
  }, { passive: false });

  // -------------------------------------------------------------- emotion

  function setEmotion(name) {
    const target = Emotions.isEmotion(name) ? name : "neutral";
    const now = performance.now();
    S.emoFrom = currentEmotion(now);
    S.emoTo = Emotions.get(target);
    S.emoStart = now;
    S.emotion = target;
    root.style.setProperty("--glow-color", Emotions.glowColor(target));
  }

  function currentEmotion(now) {
    const t = Eyes.easeInOut((now - S.emoStart) / Emotions.TRANSITION_MS);
    return Emotions.mix(S.emoFrom, S.emoTo, t);
  }

  // ---------------------------------------------------------------- sleep

  const SLEEP_LEVEL = { awake: 0, sleepy: 1, asleep: 2 };
  const GLOW = { awake: 1, sleepy: 0.6, asleep: 0.1 };

  function setSleep(state) {
    if (!(state in SLEEP_LEVEL) || state === S.sleep) return;
    S.sleep = state;
    if (state === "awake") {
      S.nextBlinkAt = performance.now() + 250; // a waking blink
    }
  }

  // ---------------------------------------------------------------- blink

  function startBlink(now) {
    const emo = currentEmotion(now);
    S.blinkDur = emo.blinkMs * (S.sleep === "sleepy" ? 2.2 : 1);
    S.blinkStart = now;
  }

  function scheduleBlinks(now) {
    if (now < S.nextBlinkAt) return;
    startBlink(now);
    const sleepy = S.sleep !== "awake" || S.emotion === "sleepy";
    S.nextBlinkAt = now + (sleepy ? rand(2200, 4500) : rand(3000, 7000));
  }

  // ------------------------------------------------------------------ amp

  /** Ramp --amp 0 -> 1 over 2 s, then fall back to 0 (audio stand-in). */
  function previewAmp() {
    S.ampAnim = { start: performance.now(), dur: 2000 };
  }

  function setAmp(v) {
    S.ampAnim = null;
    S.amp = Math.max(0, Math.min(1, Number(v) || 0));
  }

  // ------------------------------------------------------------------ sfx

  let audio = null;
  function playSfx(name) {
    if (S.muted || !name || name === "none") return;
    try {
      audio = audio || new AudioContext();
      const t = audio.currentTime;
      const osc = audio.createOscillator();
      const gain = audio.createGain();
      osc.connect(gain).connect(audio.destination);
      if (name === "pop") {
        osc.type = "sine";
        osc.frequency.setValueAtTime(520, t);
        osc.frequency.exponentialRampToValueAtTime(140, t + 0.09);
        gain.gain.setValueAtTime(0.35, t);
        gain.gain.exponentialRampToValueAtTime(0.001, t + 0.12);
        osc.start(t);
        osc.stop(t + 0.13);
      } else if (name === "blip") {
        osc.type = "square";
        osc.frequency.setValueAtTime(880, t);
        osc.frequency.setValueAtTime(1320, t + 0.05);
        gain.gain.setValueAtTime(0.08, t);
        gain.gain.exponentialRampToValueAtTime(0.001, t + 0.12);
        osc.start(t);
        osc.stop(t + 0.13);
      } else if (name === "vine_boom") {
        // Phase 2 stand-in until the user-supplied assets/sfx/vine_boom file is wired up.
        osc.type = "sine";
        osc.frequency.setValueAtTime(110, t);
        osc.frequency.exponentialRampToValueAtTime(38, t + 0.6);
        gain.gain.setValueAtTime(0.6, t);
        gain.gain.exponentialRampToValueAtTime(0.001, t + 0.9);
        osc.start(t);
        osc.stop(t + 0.92);
      }
    } catch (_) {
      /* audio is optional */
    }
  }

  // --------------------------------------------------------------- bubble

  let bubbleTimer = null;
  function showBubble(text, ms, kind) {
    bubble.textContent = text;
    bubble.classList.toggle("error", kind === "error");
    bubble.classList.toggle("proactive", kind === "proactive");
    bubble.classList.add("show");
    clearTimeout(bubbleTimer);
    bubbleTimer = setTimeout(() => bubble.classList.remove("show"), ms || 2500 + text.length * 45);
  }

  // ------------------------------------------------------------- messages

  window.addEventListener("orb:message", (e) => {
    const m = e.detail || {};
    const view = window.OrbMessages.present(m);
    if (!view) return;
    if (S.sleep !== "awake") setSleep("awake");
    setEmotion(m.emotion);
    if (view.pulse) {
      // Unprompted: soft glow pulse + italic bubble (there is no user line to answer).
      glowEl.classList.remove("pulse");
      void glowEl.offsetWidth;
      glowEl.classList.add("pulse");
    }
    if (view.bubble) {
      if (panelOpen() && window.OrbSettingsPanel) window.OrbSettingsPanel.close(); // never hide a reply
      showBubble(view.bubble, 0, view.kind);
    }
    playSfx(m.sfx);
  });
  glowEl.addEventListener("animationend", () => glowEl.classList.remove("pulse"));

  function showError(text) {
    showBubble(String(text), 3500, "error");
  }

  // ------------------------------------------------------------ orb state

  /** Voice state from the server: drives <html data-orb-state> (colours live in orb.css). */
  function setOrbState(state) {
    const next = window.OrbMessages.orbState(state);
    if (root.dataset.orbState === next) return;
    root.dataset.orbState = next;
    S.orbState = next;
    S.stateT0 = performance.now(); // every state's pulse starts from rest
    if (next !== "idle" && S.sleep !== "awake") setSleep("awake");
  }

  // -------------------------------------------------------------- sending

  /**
   * Hand a message to the active feed. Returns true if it was accepted.
   * Only the screenshot button sends chats now (image + prompt); the terminal is the
   * only text chat surface.
   */
  function sendMessage(msg) {
    if (S.busy) {
      showError("Hang on, still thinking about the last one.");
      return false;
    }
    if (!S.feed) {
      showError("Not connected yet.");
      return false;
    }
    const res = S.feed.send(msg) || { ok: false, error: "Not sent." };
    if (!res.ok) {
      showError(res.error || "Not sent.");
      return false;
    }
    window.dispatchEvent(new CustomEvent("orb:send", { detail: { text: msg.text, image: Boolean(msg.image_b64) } }));
    return true;
  }

  function setBusy(b) {
    S.busy = Boolean(b);
    btn.shot.disabled = S.busy;
    bubble.classList.toggle("waiting", S.busy);
  }

  function setConnection(state) {
    const was = S.connection;
    S.connection = state;
    conn.hidden = state === "open" || state === "init";
    conn.title = state === "connecting" ? "Connecting to neuro…" : "Connection lost: retrying";
    if (was === "open" && state !== "open") showError("Lost connection to neuro, retrying…");
  }

  let chipTimer = null;
  function showChip(text, ms) {
    chip.textContent = text;
    chip.hidden = false;
    clearTimeout(chipTimer);
    chipTimer = setTimeout(() => {
      chip.hidden = true;
    }, ms || 1000);
  }

  // ------------------------------------------------------------ hover bar

  /** Mute voice + sfx. opts.persist === false when the value came from the server. */
  function setMuted(muted, opts) {
    const m = Boolean(muted);
    if (m === S.muted) return;
    S.muted = m;
    btn.mute.setAttribute("aria-pressed", String(S.muted));
    btn.mute.title = S.muted ? "Unmute sounds" : "Mute sounds";
    const persist = !(opts && opts.persist === false);
    window.dispatchEvent(new CustomEvent("orb:mute", { detail: { muted: S.muted, persist } }));
  }

  const THEMES = ["midnight", "mono", "amber"];
  function setTheme(name) {
    const theme = THEMES.includes(name) ? name : "midnight";
    root.dataset.theme = theme;
  }

  btn.mute.addEventListener("click", () => setMuted(!S.muted));
  // btn.shot is wired by screenshot.js (the only manual screenshot trigger).
  btn.settings.addEventListener("click", () => {
    if (!window.OrbSettingsPanel) return;
    bubble.classList.remove("show");
    window.OrbSettingsPanel.toggle();
    btn.settings.setAttribute("aria-pressed", String(panelOpen()));
    setBar(true);
    setOver(true);
  });
  if (panel) {
    new MutationObserver(() => btn.settings.setAttribute("aria-pressed", String(panelOpen()))).observe(panel, {
      attributes: true,
      attributeFilter: ["class"],
    });
  }
  btn.popback.addEventListener("click", () => bridge.popback());

  // Ctrl+Q quits the orb (same path as Pop-back); Esc never quits.
  window.addEventListener("keydown", (e) => {
    if (e.ctrlKey && !e.altKey && !e.shiftKey && e.key.toLowerCase() === "q") {
      e.preventDefault();
      bridge.popback();
    }
  });

  // ------------------------------------------------------------- drawing

  function eyePath(c, w, h) {
    c.beginPath();
    c.roundRect(-w / 2, -h / 2, w, h, w / 2);
  }

  /** Draw one eye's shape into `c` at (x, y). Lids/crescent are cut with destination-out. */
  function drawEye(c, x, y, w, h, p, closure, isLeft, gaze, squash) {
    const upper = Math.min(1, p.upper + (1 - p.upper) * closure);
    if (upper >= 0.985) return false; // fully closed

    c.save();
    c.translate(x, y);
    // Foreshortening: compress along the gaze direction as the eyes turn toward the rim.
    c.rotate(gaze.angle);
    c.scale(squash, 1);
    c.rotate(-gaze.angle);
    c.scale(p.scale, p.scale);

    const sm = Math.max(0, Math.min(1, p.smile));
    c.globalCompositeOperation = "source-over";
    c.globalAlpha = 1 - sm; // happy cross-fades the capsule into an arc
    c.fillStyle = "#fff";
    eyePath(c, w, h);
    c.fill();
    c.globalAlpha = 1;

    // Both eyes share one layer: confine the lid cuts to this eye's own (padded) box, or the
    // oversized, tilted cut rects erase the other eye when sideways gaze pulls them together.
    // Padded so the clip's anti-aliased edge falls on empty pixels, not on the eye's rim.
    const clip = Eyes.lidClipBox(w, h);
    c.beginPath();
    c.rect(clip.x0, clip.y0, clip.x1 - clip.x0, clip.y1 - clip.y0);
    c.clip();
    c.globalCompositeOperation = "destination-out";
    c.fillStyle = "#000";
    if (upper > 0.001) {
      c.save();
      c.translate(0, -h / 2 + upper * h);
      c.rotate(isLeft ? p.tilt : -p.tilt); // positive tilt drops the inner corner
      c.fillRect(-w * 3, -h * 3, w * 6, h * 3);
      c.restore();
    }
    if (p.lower > 0.001) {
      c.fillRect(-w * 3, h / 2 - p.lower * h, w * 6, h * 3);
    }
    c.restore();

    // Happy: a thick rounded arc (^) cross-faded with the capsule as `smile` rises.
    if (sm > 0.001) {
      c.save();
      c.translate(x, y);
      c.rotate(gaze.angle);
      c.scale(squash, 1);
      c.rotate(-gaze.angle);
      c.scale(p.scale, p.scale * (1 - closure));
      c.globalAlpha = sm;
      c.strokeStyle = "#fff";
      c.lineCap = "round";
      c.lineWidth = w * Eyes.ARC.line;
      c.beginPath();
      c.arc(0, h * Eyes.ARC.cy, w * Eyes.ARC.rad, Eyes.ARC.a0, Eyes.ARC.a1);
      c.stroke();
      c.restore();
    }
    return true;
  }

  function drawClosed(c, x, y, w, h, alpha) {
    // Sleeping eye: a soft downward arc.
    c.save();
    c.translate(x, y + h * 0.1);
    c.strokeStyle = `rgba(235, 245, 255, ${alpha})`;
    c.lineWidth = Math.max(1.5, w * 0.22);
    c.lineCap = "round";
    c.beginPath();
    c.arc(0, -w * 0.55, w * 0.85, Math.PI * 0.2, Math.PI * 0.8);
    c.stroke();
    c.restore();
  }

  function render(now) {
    const R = S.orb.r * S.dpr;
    const W = canvas.width;
    const H = canvas.height;
    ctx.clearRect(0, 0, W, H);
    offCtx.clearRect(0, 0, W, H);

    const emo = currentEmotion(now);

    // --- gaze target
    let tx = 0;
    let ty = 0;
    if (Number.isFinite(S.cursor.x)) {
      const g = Eyes.computeGaze(S.cursor, { x: S.orb.cx, y: S.orb.cy }, S.orb.r);
      tx = g.nx;
      ty = g.ny;
    }
    // idle gaze drift when the cursor is still
    if (now - S.cursorMovedAt > 1500 && S.sleep !== "asleep") {
      if (now >= S.nextDriftAt) {
        S.drift = { x: rand(-0.22, 0.22), y: rand(-0.16, 0.16) };
        S.nextDriftAt = now + rand(2000, 5000);
      }
    } else {
      S.drift = { x: 0, y: 0 };
      S.nextDriftAt = now + rand(2000, 5000);
    }
    tx += S.drift.x + emo.gx;
    ty += S.drift.y + emo.gy;
    if (S.sleep === "asleep") {
      tx = 0;
      ty = 0.12;
    }

    const dt = Math.min(64, now - (render.last || now));
    render.last = now;
    const tau = now < S.snapUntil ? 12 : S.sleep === "awake" ? 90 : 260;
    const k = 1 - Math.exp(-dt / tau);
    S.gaze.x += (tx - S.gaze.x) * k;
    S.gaze.y += (ty - S.gaze.y) * k;

    const g = Eyes.fromNormal(S.gaze.x, S.gaze.y, R);
    const squash = Eyes.squashFor(g);

    // --- sleep level and lids
    S.sleepLevel += (SLEEP_LEVEL[S.sleep] - S.sleepLevel) * (1 - Math.exp(-dt / 350));
    const sleepyLid = Math.min(1, Math.max(0, S.sleepLevel)) * 0.38;
    const asleep = Math.max(0, S.sleepLevel - 1); // 0..1 closing into sleep

    scheduleBlinks(now);
    const blink = Eyes.blinkAmount(now - S.blinkStart, S.blinkDur);
    const closure = Math.min(1, Math.max(blink, asleep * 1.05));

    const w = R * Eyes.EYE_W;
    const h = R * Eyes.EYE_H;
    const cx = W / 2;
    const cy = H / 2 + R * Eyes.EYE_Y;
    const pL = Object.assign({}, emo.left, { upper: Math.min(1, emo.left.upper + sleepyLid * (1 - emo.left.upper)) });
    const pR = Object.assign({}, emo.right, { upper: Math.min(1, emo.right.upper + sleepyLid * (1 - emo.right.upper)) });

    const openL = drawEye(offCtx, cx + g.offsets.left.x, cy + g.offsets.left.y, w, h, pL, closure, true, g, squash);
    const openR = drawEye(offCtx, cx + g.offsets.right.x, cy + g.offsets.right.y, w, h, pR, closure, false, g, squash);

    // composite the eye shapes once, with a glow that follows the cut shapes
    const glowA = 0.55 * S.glowMult + S.amp * 0.3;
    const sf = S.stateFrame;
    const eyeRgb = sf ? sf.eyeRgb : States.EYE_BASE;
    const eyeBoost = sf ? S.stateVis.eye : 0; // state-tinted eyes glow harder
    ctx.save();
    ctx.shadowColor = `rgba(${eyeRgb[0]}, ${eyeRgb[1]}, ${eyeRgb[2]}, ${Math.min(1, glowA + eyeBoost * 0.35)})`;
    ctx.shadowBlur = R * 0.22 * (0.6 + S.amp * 0.6 + eyeBoost * 0.7);
    ctx.globalAlpha = 0.55 + 0.45 * Math.min(1, S.glowMult + 0.2);
    ctx.drawImage(off, 0, 0);
    ctx.restore();

    if (asleep > 0.7) {
      const a = 0.25 + 0.25 * S.glowMult;
      if (!openL) drawClosed(ctx, cx + g.offsets.left.x, cy + g.offsets.left.y, w, h, a);
      if (!openR) drawClosed(ctx, cx + g.offsets.right.x, cy + g.offsets.right.y, w, h, a);
    }
  }

  // ------------------------------------------------------------ state visuals

  function applyState(now) {
    const dt = Math.min(64, now - (applyState.last || now));
    applyState.last = now;
    S.stateVis = States.mix(S.stateVis, States.get(S.orbState), 1 - Math.exp(-dt / 140));
    const level = S.pulseOverride != null ? S.pulseOverride : States.pulseLevel(S.orbState, now - S.stateT0);
    const f = States.frameValues(S.stateVis, level, States.pulseScale(S.orbState, level));
    S.stateFrame = f;
    root.style.setProperty("--state-rgb", f.rgb.join(", "));
    root.style.setProperty("--state-tint", f.tint.toFixed(3));
    root.style.setProperty("--state-halo", f.halo.toFixed(3));
    root.style.setProperty("--state-ring", f.ring.toFixed(3));
    root.style.setProperty("--state-scale", f.scale.toFixed(4));
    root.style.setProperty("--state-dim", f.dim.toFixed(3));
  }

  // ------------------------------------------------------------------ loop

  let frames = 0;
  let fpsAt = performance.now();

  function frame(now) {
    // amp preview
    if (S.ampAnim) {
      const t = (now - S.ampAnim.start) / S.ampAnim.dur;
      if (t >= 1) {
        S.amp = 0;
        S.ampAnim = null;
      } else {
        S.amp = t;
      }
    }
    // glow: breathing + amp, scaled by sleep state
    S.glowMult += (GLOW[S.sleep] - S.glowMult) * 0.05;
    root.style.setProperty("--amp", S.amp.toFixed(3));
    root.style.setProperty("--breath", Eyes.breath(now).toFixed(4));
    root.style.setProperty("--glow-mult", S.glowMult.toFixed(3));
    applyState(now);

    render(now);

    frames += 1;
    if (now - fpsAt >= 1000) {
      S.fps = frames;
      frames = 0;
      fpsAt = now;
    }
    if (S.devOn) {
      dev.textContent =
        `emotion ${S.emotion}\namp     ${S.amp.toFixed(2)}\nsleep   ${S.sleep}\n` +
        `gaze    ${S.gaze.x.toFixed(2)},${S.gaze.y.toFixed(2)}\nover    ${S.over}\nfps     ${S.fps}` +
        (S.devInfo ? `\n${S.devInfo}` : "");
    }
    requestAnimationFrame(frame);
  }

  // ------------------------------------------------------------- public API

  window.OrbUI = {
    setEmotion,
    get emotion() {
      return S.emotion;
    },
    setSleep,
    get sleep() {
      return S.sleep;
    },
    previewAmp,
    setAmp,
    get amp() {
      return S.amp;
    },
    toggleDev() {
      if (!S.devAllowed) return false;
      S.devOn = !S.devOn;
      dev.hidden = !S.devOn;
      return S.devOn;
    },
    // Phase 3 wiring
    setFeed(feed) {
      S.feed = feed;
    },
    sendMessage,
    setBusy,
    get busy() {
      return S.busy;
    },
    setOrbState,
    get orbState() {
      return root.dataset.orbState || "idle";
    },
    /** Capture harness only: freeze the state pulse at a level 0..1 (null = animate). */
    setPulseOverride(level) {
      S.pulseOverride = level == null ? null : Math.max(0, Math.min(1, Number(level)));
    },
    /** Skip the state cross-fade (capture harness). */
    snapState() {
      S.stateVis = States.mix(States.get(S.orbState), States.get(S.orbState), 0);
    },
    get muted() {
      return S.muted;
    },
    // Phase 4
    setMuted,
    setTheme,
    get theme() {
      return root.dataset.theme || "midnight";
    },
    /** The user is using the orb right now (hover, text box, settings): no proactive turns. */
    get engaged() {
      return S.over || S.dragging || panelOpen();
    },
    setConnection,
    showError,
    showChip,
    setDevInfo(text) {
      S.devInfo = String(text || "");
    },
  };

  // The D overlay is allowed with --dev, and in live mode (it shows quota + mood).
  bridge.getConfig().then((cfg) => {
    S.devAllowed = Boolean(cfg.dev || !cfg.fake);
  });

  window.addEventListener("resize", layout);
  layout();
  requestAnimationFrame(frame);
})();
