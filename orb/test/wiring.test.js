// Plain-node tests for the Phase 3 pure helpers: ws reconnect/backoff, audio RMS, screen selection.
const test = require("node:test");
const assert = require("node:assert/strict");

const Ws = require("../renderer/ws_client.js");
const Audio = require("../renderer/audio.js");
const Shot = require("../renderer/screenshot.js");
const Emotions = require("../renderer/emotions.js");

const close = (a, b, eps = 1e-9) => assert.ok(Math.abs(a - b) <= eps, `${a} != ${b}`);

// --------------------------------------------------------------- ws_client

class MockWS {
  static instances = [];
  constructor(url) {
    this.url = url;
    this.readyState = 0;
    this.sent = [];
    MockWS.instances.push(this);
  }
  send(data) {
    this.sent.push(JSON.parse(data));
  }
  close() {
    this.readyState = 3;
    this.onclose && this.onclose({});
  }
  // test drivers
  open() {
    this.readyState = 1;
    this.onopen && this.onopen({});
  }
  fail() {
    this.readyState = 3;
    this.onerror && this.onerror({});
    this.onclose && this.onclose({});
  }
  receive(obj) {
    this.onmessage && this.onmessage({ data: typeof obj === "string" ? obj : JSON.stringify(obj) });
  }
}

function harness() {
  MockWS.instances = [];
  const timers = [];
  const states = [];
  const messages = [];
  const client = Ws.createClient({
    url: Ws.buildWsUrl(8765, "s3cr3t/+"),
    WebSocketImpl: MockWS,
    setTimer: (fn, ms) => (timers.push({ fn, ms }), timers.length),
    clearTimer: () => {},
    onState: (s, info) => states.push([s, info]),
    onMessage: (m) => messages.push(m),
  });
  const fireTimer = () => timers.shift().fn();
  return { client, timers, states, messages, fireTimer, last: () => MockWS.instances.at(-1) };
}

test("backoff: 1s, 2s, 4s, 8s, then capped at 10s", () => {
  assert.deepEqual([0, 1, 2, 3, 4, 5, 20].map(Ws.backoffDelay), [1000, 2000, 4000, 8000, 10000, 10000, 10000]);
});

test("url building and redaction", () => {
  const url = Ws.buildWsUrl(8765, "a b&c");
  assert.equal(url, "ws://127.0.0.1:8765/ws?token=a%20b%26c");
  assert.equal(Ws.redactUrl(url), "ws://127.0.0.1:8765/ws?token=***");
  assert.ok(!Ws.redactUrl(url).includes("a%20b"));
  assert.equal(Ws.httpBase("8765"), "http://127.0.0.1:8765");
});

test("reconnects with growing backoff to the same url (same token)", () => {
  const h = harness();
  h.client.start();
  const url = h.last().url;
  const delays = [];
  for (let i = 0; i < 6; i++) {
    h.last().fail();
    delays.push(h.timers[0].ms);
    h.fireTimer();
  }
  assert.deepEqual(delays, [1000, 2000, 4000, 8000, 10000, 10000]);
  assert.equal(MockWS.instances.length, 7);
  assert.ok(MockWS.instances.every((ws) => ws.url === url));
});

test("a successful open resets the backoff", () => {
  const h = harness();
  h.client.start();
  h.last().fail();
  h.fireTimer();
  h.last().fail();
  assert.equal(h.timers[0].ms, 2000);
  h.fireTimer();
  h.last().open();
  assert.equal(h.client.state, "open");
  h.last().fail();
  assert.equal(h.timers[0].ms, 1000);
});

test("send only while open; messages parsed; bad JSON ignored", () => {
  const h = harness();
  h.client.start();
  assert.equal(h.client.send({ type: "chat", text: "hi" }), false);
  h.last().open();
  assert.equal(h.client.send({ type: "chat", text: "hi" }), true);
  assert.deepEqual(h.last().sent, [{ type: "chat", text: "hi" }]);
  h.last().receive({ type: "reply", id: "x", reply: "yo" });
  h.last().receive("{not json");
  assert.deepEqual(h.messages, [{ type: "reply", id: "x", reply: "yo" }]);
});

test("stop() closes without scheduling a reconnect", () => {
  const h = harness();
  h.client.start();
  h.last().open();
  h.client.stop();
  assert.equal(h.timers.length, 0);
  assert.equal(h.client.state, "closed");
  assert.deepEqual(h.states.at(-1), ["closed", { stopped: true }]);
});

test("error codes map to friendly text", () => {
  assert.match(Ws.errorText("busy"), /still thinking/);
  assert.match(Ws.errorText("weird_code"), /weird_code/);
});

// ------------------------------------------------------------------- audio

test("rms of silence is 0", () => {
  assert.equal(Audio.rms(new Uint8Array(256).fill(128)), 0);
  assert.equal(Audio.rms(new Uint8Array(0)), 0);
});

test("rms of a full-scale square wave is ~1", () => {
  const buf = new Uint8Array(256).map((_, i) => (i % 2 ? 0 : 255));
  close(Audio.rms(buf), Math.sqrt((1 + (127 / 128) ** 2) / 2), 1e-12);
});

test("rms of a half-scale square wave is 0.5", () => {
  const buf = new Uint8Array(256).map((_, i) => (i % 2 ? 64 : 192));
  close(Audio.rms(buf), 0.5);
});

test("rms of a sine is amplitude / sqrt(2)", () => {
  const n = 256;
  const buf = new Uint8Array(n).map((_, i) => Math.round(128 + 100 * Math.sin((2 * Math.PI * 4 * i) / n)));
  close(Audio.rms(buf), 100 / 128 / Math.SQRT2, 0.01);
});

test("normalizeAmp gates noise, applies gain, clamps", () => {
  assert.equal(Audio.normalizeAmp(0.01), 0);
  close(Audio.normalizeAmp(0.1), 0.3);
  assert.equal(Audio.normalizeAmp(0.5), 1);
  assert.equal(Audio.normalizeAmp(NaN), 0);
});

test("ema smooths toward the target", () => {
  close(Audio.ema(0, 1, 0.35), 0.35);
  let v = 0;
  for (let i = 0; i < 30; i++) v = Audio.ema(v, 1);
  assert.ok(v > 0.999);
});

test("stripEmoji keeps the system voice from reading emoji, and keeps other symbols", () => {
  assert.equal(Audio.stripEmoji("hello \u{1F44B} world"), "hello world");
  assert.equal(Audio.stripEmoji("Nice \u{1F44D}\u{1F3FD}."), "Nice.");
  assert.equal(Audio.stripEmoji("\u2764\uFE0F"), "");
  assert.equal(Audio.stripEmoji("20\u00B0C \u2014 ok"), "20\u00B0C \u2014 ok");
});

test("stripCues removes inline delivery cues for the system voice", () => {
  assert.equal(Audio.stripCues("[sigh] You said [whispers] later."), "You said later.");
  assert.equal(Audio.stripCues("no cues"), "no cues");
});

// -------------------------------------------------------------- screenshot

const src = (id, display_id) => ({ id, display_id, name: id });

test("picks the source whose display_id matches the primary display", () => {
  const sources = [src("screen:1:0", "222"), src("screen:0:0", "111")];
  assert.equal(Shot.selectPrimarySource(sources, 222).id, "screen:1:0");
});

test("falls back to screen:0:0, then the first screen", () => {
  assert.equal(Shot.selectPrimarySource([src("screen:1:0", ""), src("screen:0:0", "")], 999).id, "screen:0:0");
  assert.equal(Shot.selectPrimarySource([src("screen:5:0", ""), src("screen:6:0", "")], null).id, "screen:5:0");
});

test("ignores window sources and handles empty input", () => {
  assert.equal(Shot.selectPrimarySource([src("window:9:0", "1"), src("screen:2:0", "")], 1).id, "screen:2:0");
  assert.equal(Shot.selectPrimarySource([], 1), null);
  assert.equal(Shot.selectPrimarySource(undefined, 1), null);
});

test("prompt: typed text wins, else the default", () => {
  assert.equal(Shot.promptFor("  what is this error?  "), "what is this error?");
  assert.equal(Shot.promptFor("   "), "Look at my screen.");
  assert.equal(Shot.DEFAULT_PROMPT, "Look at my screen.");
});

// ---------------------------------------------------------------- emotions

test("every emotion has a glow colour", () => {
  for (const name of Emotions.NAMES) assert.match(Emotions.glowColor(name), /^rgba\(/);
  assert.equal(Emotions.glowColor("nope"), Emotions.GLOW_COLORS.neutral);
});
