// Phase 4 pure parts: activity feed throttle, settings panel keys, WS give-up watchdog,
// server-message routing (incl. a mocked screen capture for the opt-in check-in).
const test = require("node:test");
const assert = require("node:assert/strict");

const Feed = require("../renderer/idle_feed.js");
const Panel = require("../renderer/settings_panel.js");
const Ws = require("../renderer/ws_client.js");

// ------------------------------------------------------------- idle feed

function feedHarness() {
  let t = 0;
  const sent = [];
  let connected = true;
  const feed = Feed.createActivityFeed({
    now: () => t,
    send: (m) => (connected ? (sent.push(m), true) : false),
  });
  return {
    feed, sent,
    at: (ms) => (t = ms),
    disconnect: () => (connected = false),
    connect: () => (connected = true),
  };
}

test("activity: one message per interval, nothing in between", () => {
  const h = feedHarness();
  for (let ms = 0; ms <= 12000; ms += 1000) {
    h.at(ms);
    h.feed.tick(undefined, false);
  }
  assert.equal(Feed.INTERVAL_MS, 5000);
  assert.equal(h.sent.length, 3); // t = 0, 5000, 10000
  assert.deepEqual(Object.keys(h.sent[0]).sort(), ["cursor_speed", "last_interaction_ms", "orb_hovered", "type"]);
  assert.equal(h.sent[0].type, "activity");
});

test("activity: last_interaction_ms grows while idle and resets on cursor movement", () => {
  const h = feedHarness();
  h.at(0);
  h.feed.noteCursor(100, 100);
  h.at(9000);
  assert.equal(h.feed.snapshot().last_interaction_ms, 9000);
  h.feed.noteCursor(101, 100); // 1 px jitter: not the user
  assert.equal(h.feed.snapshot().last_interaction_ms, 9000);
  h.feed.noteCursor(160, 100);
  assert.equal(h.feed.snapshot().last_interaction_ms, 0);
  h.at(9500);
  h.feed.noteInteraction(); // a key press / click on the orb
  assert.equal(h.feed.snapshot().last_interaction_ms, 0);
});

test("activity: cursor speed decays to 0 once the cursor is still", () => {
  const h = feedHarness();
  h.at(0);
  h.feed.noteCursor(0, 0);
  h.at(100);
  h.feed.noteCursor(100, 0); // 1000 px/s instantaneous
  assert.ok(h.feed.snapshot().cursor_speed > 0);
  h.at(100 + Feed.STILL_MS + 1);
  assert.equal(h.feed.snapshot().cursor_speed, 0);
});

test("activity: hovered flag is passed through; not-connected retries next tick", () => {
  const h = feedHarness();
  h.disconnect();
  h.at(0);
  assert.equal(h.feed.tick(undefined, true), null);
  h.connect();
  h.at(1000);
  const msg = h.feed.tick(undefined, true);
  assert.equal(msg.orb_hovered, true);
  assert.equal(h.sent.length, 1);
});

// ---------------------------------------------------------- settings panel

test("settings: Up/Down/Tab wrap around the three rows", () => {
  let m = Panel.createModel({ theme: "midnight", muted: false });
  assert.deepEqual(Panel.ROWS, ["theme", "mute", "size"]);
  m = Panel.handleKey(m, "ArrowUp").model;
  assert.equal(m.index, 2);
  m = Panel.handleKey(m, "ArrowDown").model;
  assert.equal(m.index, 0);
  m = Panel.handleKey(m, "Tab", false).model;
  assert.equal(m.index, 1);
  m = Panel.handleKey(m, "Tab", true).model;
  assert.equal(m.index, 0);
});

test("settings: Enter / Left / Right change the theme through all three", () => {
  let m = Panel.createModel({ theme: "midnight" });
  const seen = [];
  for (let i = 0; i < 3; i++) {
    const r = Panel.handleKey(m, "Enter");
    m = r.model;
    seen.push(r.action.theme);
  }
  assert.deepEqual(seen, ["mono", "amber", "midnight"]);
  assert.deepEqual(Panel.handleKey(m, "ArrowLeft").action, { type: "theme", theme: "amber" });
  assert.deepEqual(Panel.handleKey(m, "ArrowRight").action, { type: "theme", theme: "mono" });
});

test("settings: mute toggles, size resets, Esc closes, other keys do nothing", () => {
  let m = Panel.createModel({ muted: false });
  m = Panel.handleKey(m, "ArrowDown").model;
  let r = Panel.handleKey(m, "Enter");
  assert.deepEqual(r.action, { type: "mute", muted: true });
  r = Panel.handleKey(r.model, " ");
  assert.deepEqual(r.action, { type: "mute", muted: false });
  assert.equal(Panel.handleKey(r.model, "ArrowLeft").action, null); // Left/Right only on theme
  m = Panel.handleKey(r.model, "ArrowDown").model;
  assert.deepEqual(Panel.handleKey(m, "Enter").action, { type: "reset-size" });
  assert.deepEqual(Panel.handleKey(m, "Escape").action, { type: "close" });
  assert.equal(Panel.handleKey(m, "x").action, null);
});

test("settings: unknown theme falls back to midnight; hint names F1", () => {
  assert.equal(Panel.createModel({ theme: "neon" }).theme, "midnight");
  assert.equal(Panel.cycleTheme("neon", 1), "mono");
  assert.match(Panel.TERMINAL_HINT, /F1/);
});

// ------------------------------------------------------------ give-up watchdog

class MockWS {
  static instances = [];
  constructor(url) {
    this.url = url;
    this.readyState = 0;
    this.sent = [];
    MockWS.instances.push(this);
  }
  send(d) {
    this.sent.push(JSON.parse(d));
  }
  close() {
    this.readyState = 3;
    this.onclose && this.onclose({});
  }
  open() {
    this.readyState = 1;
    this.onopen && this.onopen({});
  }
  fail() {
    this.readyState = 3;
    this.onclose && this.onclose({});
  }
}

function giveUpHarness() {
  MockWS.instances = [];
  let t = 0;
  const timers = [];
  const states = [];
  let gaveUp = 0;
  const client = Ws.createClient({
    url: "ws://127.0.0.1:1/ws?token=x",
    WebSocketImpl: MockWS,
    setTimer: (fn, ms) => (timers.push({ fn, ms }), timers.length),
    clearTimer: () => {},
    onState: (s, info) => states.push([s, info]),
    giveUpMs: Ws.GIVE_UP_MS,
    now: () => t,
    onGiveUp: () => (gaveUp += 1),
  });
  // Fail the current socket, then advance the fake clock by the backoff and reconnect.
  const failAndWait = () => {
    MockWS.instances.at(-1).fail();
    if (!timers.length) return;
    const next = timers.shift();
    t += next.ms;
    next.fn();
  };
  return { client, timers, states, failAndWait, gaveUp: () => gaveUp, at: (ms) => (t = ms), now: () => t };
}

test("give-up: quits after the server is unreachable for 60 s, not before", () => {
  const h = giveUpHarness();
  h.client.start();
  h.client.state; // connecting
  MockWS.instances.at(-1).open();
  h.at(1000);
  // server dies
  while (h.gaveUp() === 0 && h.now() < 120000) h.failAndWait();
  assert.equal(h.gaveUp(), 1);
  assert.ok(h.now() - 1000 >= Ws.GIVE_UP_MS, `gave up after ${h.now() - 1000} ms`);
  assert.ok(h.now() - 1000 < Ws.GIVE_UP_MS + Ws.MAX_DELAY_MS + 1);
  assert.deepEqual(h.states.at(-1), ["closed", { gaveUp: true }]);
  assert.equal(h.timers.length, 0); // no further reconnects
});

test("give-up: a successful reconnect resets the 60 s window", () => {
  const h = giveUpHarness();
  h.client.start();
  MockWS.instances.at(-1).open();
  for (let i = 0; i < 4; i++) h.failAndWait(); // ~15 s down
  MockWS.instances.at(-1).open(); // back
  const backAt = h.now();
  h.at(backAt + 50000);
  for (let i = 0; i < 3; i++) h.failAndWait(); // 7 s down after the reset
  assert.equal(h.gaveUp(), 0);
});

test("give-up: never-connected also counts from start()", () => {
  const h = giveUpHarness();
  h.client.start();
  while (h.gaveUp() === 0 && h.now() < 120000) h.failAndWait();
  assert.equal(h.gaveUp(), 1);
  assert.ok(h.now() >= Ws.GIVE_UP_MS);
});

test("give-up is off without giveUpMs (Phase 3 behaviour)", () => {
  MockWS.instances = [];
  const timers = [];
  let t = 0;
  const client = Ws.createClient({
    url: "ws://x", WebSocketImpl: MockWS, now: () => t,
    setTimer: (fn, ms) => (timers.push({ fn, ms }), timers.length), clearTimer: () => {},
  });
  client.start();
  for (let i = 0; i < 30; i++) {
    MockWS.instances.at(-1).fail();
    const next = timers.shift();
    t += next.ms;
    next.fn();
  }
  assert.ok(t > 200000 && client.state === "connecting");
});

// ------------------------------------------------------------- message routing

function routeDeps(overrides) {
  const calls = [];
  const UI = {
    showError: (t) => calls.push(["error", t]),
    setSleep: (s) => calls.push(["sleep", s]),
    setTheme: (t) => calls.push(["theme", t]),
    setMuted: (m, o) => calls.push(["muted", m, o]),
  };
  const deps = Object.assign(
    {
      UI,
      setBusy: (b) => calls.push(["busy", b]),
      dispatch: (d) => calls.push(["dispatch", d.type]),
      send: (o) => (calls.push(["send", o]), true),
      captureScreen: null,
      panel: { sync: (v) => calls.push(["panel", v]) },
    },
    overrides || {}
  );
  return { deps, calls };
}

test("route: reply clears busy; proactive is dispatched without touching busy", () => {
  const { deps, calls } = routeDeps();
  Ws.routeMessage({ type: "reply", reply: "x" }, deps);
  Ws.routeMessage({ type: "proactive", reply: "y", source: "proactive" }, deps);
  assert.deepEqual(calls, [["busy", false], ["dispatch", "reply"], ["dispatch", "proactive"]]);
});

test("route: idle state, settings, errors", () => {
  const { deps, calls } = routeDeps();
  Ws.routeMessage({ type: "idle", state: "sleepy" }, deps);
  Ws.routeMessage({ type: "settings", theme: "amber", muted: true }, deps);
  Ws.routeMessage({ type: "error", error: "busy" }, deps);
  Ws.routeMessage({ type: "mystery" }, deps);
  assert.deepEqual(calls[0], ["sleep", "sleepy"]);
  assert.deepEqual(calls[1], ["theme", "amber"]);
  assert.deepEqual(calls[2], ["muted", true, { persist: false }]); // server value: not re-sent
  assert.deepEqual(calls[3], ["panel", { theme: "amber", muted: true }]);
  assert.deepEqual(calls[4], ["busy", false]);
  assert.match(calls[5][1], /still thinking/);
  assert.equal(calls.length, 6);
});

test("route: request_screenshot answers with a mocked capture", async () => {
  const { deps, calls } = routeDeps({
    captureScreen: async () => ({ ok: true, base64: "UE5H", mime: "image/png" }),
  });
  await Ws.routeMessage({ type: "request_screenshot", id: "abc" }, deps);
  assert.deepEqual(calls, [
    ["send", { type: "screenshot", id: "abc", ok: true, image_b64: "UE5H", image_mime: "image/png" }],
  ]);
});

test("route: request_screenshot reports failure when capture fails or throws", async () => {
  for (const captureScreen of [async () => ({ ok: false }), async () => { throw new Error("x"); }, null]) {
    const { deps, calls } = routeDeps({ captureScreen });
    await Ws.routeMessage({ type: "request_screenshot", id: "z" }, deps);
    assert.deepEqual(calls, [["send", { type: "screenshot", id: "z", ok: false }]]);
  }
});
