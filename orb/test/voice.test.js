// Voice (STT) additions in the renderer: reply display routing, orb_state handling and
// state styles, and playback notifications for the server's echo guard.
const test = require("node:test");
const assert = require("node:assert/strict");
const fs = require("node:fs");
const path = require("node:path");

const Ws = require("../renderer/ws_client.js");
const Messages = require("../renderer/messages.js");
const Audio = require("../renderer/audio.js");
const Emotions = require("../renderer/emotions.js");

const css = fs.readFileSync(path.join(__dirname, "../renderer/orb.css"), "utf8");
const html = fs.readFileSync(path.join(__dirname, "../renderer/index.html"), "utf8");

const reply = (extra) =>
  Object.assign({ type: "reply", id: "r1", reply: "hello", emotion: "happy", sfx: "none", source: "chat" }, extra);

function deps() {
  const calls = [];
  return {
    calls,
    deps: {
      UI: {
        showError: (t) => calls.push(["error", t]),
        setSleep: (s) => calls.push(["sleep", s]),
        setTheme: () => calls.push(["theme"]),
        setMuted: () => calls.push(["muted"]),
        setOrbState: (s) => calls.push(["orb_state", s]),
      },
      setBusy: (b) => calls.push(["busy", b]),
      dispatch: (d) => calls.push(["dispatch", d]),
      send: () => true,
      captureScreen: null,
      panel: null,
    },
  };
}

// ------------------------------------------------------------ display routing

test("display terminal: no bubble, still spoken", () => {
  const m = reply({ input_source: "terminal", display: "terminal", speak: true });
  assert.deepEqual(Messages.present(m), { bubble: null, kind: "", pulse: false, speak: true });
  assert.equal(Messages.isSpoken(m), true);
});

test("display both: voice, screenshot and proactive show a bubble and speak", () => {
  for (const source of ["voice", "screenshot"]) {
    const v = Messages.present(reply({ input_source: source, display: "both", speak: true }));
    assert.equal(v.bubble, "hello");
    assert.equal(v.speak, true);
  }
  const p = Messages.present({ type: "proactive", id: "p1", reply: "psst", source: "proactive",
    input_source: "proactive", display: "both", speak: true });
  assert.deepEqual(p, { bubble: "psst", kind: "proactive", pulse: true, speak: true });
});

test("display all: screenshot, proactive and Discord turns show a bubble and speak", () => {
  for (const source of ["screenshot", "discord"]) {
    const v = Messages.present(reply({ input_source: source, display: "all", speak: true }));
    assert.deepEqual(v, { bubble: "hello", kind: "", pulse: false, speak: true });
  }
  const p = Messages.present({ type: "proactive", id: "p1", reply: "psst", source: "proactive",
    input_source: "proactive", display: "all", speak: true });
  assert.deepEqual(p, { bubble: "psst", kind: "proactive", pulse: true, speak: true });
});

test("router: a Discord user_message is not shown in the orb and does not touch busy", () => {
  const { deps: d, calls } = deps();
  Ws.routeMessage({ type: "user_message", text: "hi", source: "discord", request_id: "d1" }, d);
  assert.deepEqual(calls, []);
});

test("speak false is never spoken; missing display/speak keep the old behaviour", () => {
  assert.equal(Messages.isSpoken(reply({ display: "both", speak: false })), false);
  assert.deepEqual(Messages.present(reply()), { bubble: "hello", kind: "", pulse: false, speak: true });
});

test("speak_to decides whether the orb fetches /tts; without it, speak does", async () => {
  const handlers = {};
  const fetched = [];
  const saved = { window: globalThis.window, fetch: globalThis.fetch, warn: console.warn, caf: globalThis.cancelAnimationFrame };
  globalThis.cancelAnimationFrame = () => {};
  globalThis.window = {
    OrbUI: { muted: false, setAmp() {} }, OrbMessages: Messages, addEventListener: (type, fn) => (handlers[type] = fn),
  };
  globalThis.fetch = async (url) => {
    fetched.push(url);
    throw new Error("offline");
  };
  console.warn = () => {};
  try {
    Audio.init({ base: "http://127.0.0.1:1", token: "t" });
    const count = async (extra) => {
      fetched.length = 0;
      handlers["orb:message"]({ detail: reply(extra) });
      await new Promise(setImmediate);
      return fetched.length;
    };
    assert.equal(await count({ speak: true, speak_to: ["orb"] }), 1);
    assert.equal(await count({ speak: true, speak_to: ["orb", "discord"] }), 1);
    assert.equal(await count({ speak: true, speak_to: ["discord"] }), 0);
    assert.equal(await count({ speak: false, speak_to: [] }), 0);
    assert.equal(await count({ speak: true }), 1);
    assert.equal(await count({ speak: false }), 0);
  } finally {
    globalThis.window = saved.window;
    globalThis.fetch = saved.fetch;
    globalThis.cancelAnimationFrame = saved.caf;
    console.warn = saved.warn;
  }
});

test("router: terminal-display reply is still dispatched (orb.js decides the bubble)", () => {
  const { deps: d, calls } = deps();
  const m = reply({ display: "terminal" });
  Ws.routeMessage(m, d);
  assert.deepEqual(calls, [["busy", false], ["dispatch", m]]);
});

test("router: voice_transcript is not shown in the orb and does not touch busy", () => {
  const { deps: d, calls } = deps();
  Ws.routeMessage({ type: "voice_transcript", text: "hi", input_source: "voice" }, d);
  assert.deepEqual(calls, []);
});

// ------------------------------------------------------------------ orb states

test("router: orb_state goes to UI.setOrbState", () => {
  const { deps: d, calls } = deps();
  for (const s of ["listening", "hearing", "thinking", "speaking", "listening"]) {
    Ws.routeMessage({ type: "orb_state", state: s }, d);
  }
  assert.deepEqual(calls.map((c) => c[1]), ["listening", "hearing", "thinking", "speaking", "listening"]);
  assert.ok(calls.every((c) => c[0] === "orb_state"));
});

test("orbState validates the server value", () => {
  assert.deepEqual(Messages.ORB_STATES, ["listening", "hearing", "thinking", "speaking", "idle"]);
  for (const s of Messages.ORB_STATES) assert.equal(Messages.orbState(s), s);
  assert.equal(Messages.orbState("shouting"), "idle");
  assert.equal(Messages.orbState(undefined), "idle");
});

const States = require("../renderer/states.js");

const dist = (a, b) => Math.hypot(a[0] - b[0], a[1] - b[1], a[2] - b[2]);
const emotionRgb = (name) => /rgba\((\d+), (\d+), (\d+)/.exec(Emotions.glowColor(name)).slice(1).map(Number);

test("states: pulse scale and rhythm per state", () => {
  assert.deepEqual(States.NAMES, Messages.ORB_STATES);
  assert.deepEqual(States.get("hearing").pulse, [1.06, 1000]);
  assert.deepEqual(States.get("thinking").pulse, [1.05, 2200]);
  assert.equal(States.get("idle").pulse, null);
  assert.equal(States.get("listening").pulse, null);
  assert.equal(States.get("speaking").pulse, null);
  assert.equal(States.get("bogus"), States.get("idle"));
  // cosine pulse: rest at 0 and at the period, peak at half the period
  for (const s of ["hearing", "thinking"]) {
    const [peak, period] = States.get(s).pulse;
    assert.ok(States.pulseLevel(s, 0) < 1e-9);
    assert.ok(Math.abs(States.pulseLevel(s, period / 2) - 1) < 1e-9);
    assert.ok(States.pulseLevel(s, period) < 1e-9);
    assert.equal(States.pulseScale(s, 1), peak);
    assert.equal(States.pulseScale(s, 0), 1);
  }
  assert.equal(States.pulseLevel("idle", 600), 0);
  assert.equal(States.pulseScale("idle", 1), 1);
});

test("states: idle and listening look identical, in every frame value and in the css", () => {
  assert.deepEqual(States.get("listening"), States.get("idle"));
  for (const t of [0, 250, 500, 600, 1000, 1234]) {
    const frame = (s) => {
      const level = States.pulseLevel(s, t);
      return States.frameValues(States.get(s), level, States.pulseScale(s, level));
    };
    assert.deepEqual(frame("listening"), frame("idle"));
    assert.deepEqual(frame("listening"), States.frameValues(States.get("idle"), 0, 1), "no pulse at rest");
  }
  const rgb = States.get("idle").rgb;
  assert.ok(Math.max(...rgb) - Math.min(...rgb) < 20, "neutral");
  // Any css rule keyed on one resting state must name the other too.
  const rules = css.replace(/\/\*[\s\S]*?\*\//g, "").match(/[^{}]+(?=\{)/g);
  const suffixes = (state) => rules.flatMap((r) => r.split(",")).map((r) => r.trim())
    .filter((r) => r.includes(`[data-orb-state="${state}"]`)).map((r) => r.replace(state, "*"));
  assert.ok(suffixes("idle").length > 0);
  assert.deepEqual(suffixes("listening"), suffixes("idle"));
});

test("states: hearing and thinking are visible but soft; rest and speaking add none", () => {
  for (const s of ["hearing", "thinking"]) {
    const v = States.get(s);
    assert.ok(v.halo >= 0.5 && v.halo <= 0.75, `${s} halo is soft`);
    assert.ok(v.tint >= 0.45 && v.tint <= 0.7, `${s} tints the orb body`);
    assert.ok(v.eye >= 0.5, `${s} tints the eye glow`);
    assert.ok(Math.max(...v.rgb) <= 205, `${s} is not a full-brightness colour`);
    assert.equal(v.dim, 0, `${s} replaces the emotion glow`);
  }
  for (const s of ["idle", "listening", "speaking"]) {
    const v = States.get(s);
    assert.equal(v.tint + v.halo + v.ring + v.eye, 0);
  }
  assert.ok(States.get("idle").dim < 0.4, "idle dims the glow: it is the baseline");
  assert.equal(States.get("speaking").dim, 1, "speaking keeps the emotion glow untouched");
});

test("states: colours are distinct and far from each other and from every emotion glow", () => {
  const colored = ["hearing", "thinking"].map((s) => [s, States.get(s).rgb]);
  for (const [s, rgb] of colored) {
    assert.ok(Math.max(...rgb) - Math.min(...rgb) >= 120, `${s} reads as a colour`);
    for (const name of Emotions.NAMES) {
      assert.ok(dist(rgb, emotionRgb(name)) >= 60, `${s} too close to the ${name} glow`);
    }
  }
  for (let i = 0; i < colored.length; i++) {
    for (let j = i + 1; j < colored.length; j++) {
      assert.ok(dist(colored[i][1], colored[j][1]) >= 60, `${colored[i][0]} vs ${colored[j][0]}`);
    }
  }
});

test("states: frame values tint the eye glow and breathe with the pulse", () => {
  const v = States.mix(States.get("thinking"), States.get("thinking"), 0);
  const rest = States.frameValues(v, 0, 1);
  const peak = States.frameValues(v, 1, 1.05);
  assert.ok(peak.halo > rest.halo && peak.ring >= rest.ring && peak.tint > rest.tint);
  assert.equal(peak.scale, 1.05);
  assert.deepEqual(peak.rgb, v.rgb);
  assert.ok(dist(peak.eyeRgb, v.rgb) < dist(States.EYE_BASE, v.rgb) * 0.4);
  const speaking = States.frameValues(States.get("speaking"), 0, 1);
  assert.deepEqual(speaking.eyeRgb, States.EYE_BASE); // emotion-era eye glow unchanged
  const half = States.mix(States.get("idle"), States.get("hearing"), 0.5);
  assert.ok(half.halo > 0 && half.halo < States.get("hearing").halo);
});

test("css/html: state halo, body tint and rim ring live inside the orb", () => {
  assert.match(html, /<script defer src="states.js"><\/script>/);
  assert.ok(html.indexOf('id="state-halo"') > html.indexOf('id="orb-wrap"'));
  assert.ok(html.indexOf('id="state-halo"') < html.indexOf('id="bar"'));
  assert.match(css, /#state-halo \{[^}]*opacity: var\(--state-halo\)[^}]*scale: var\(--state-scale\)/s);
  assert.match(css, /#orb::before \{[^}]*opacity: var\(--state-tint\)/s);
  assert.match(css, /#orb::after \{[^}]*opacity: var\(--state-ring\)/s);
  assert.match(css, /:root\[data-orb-state="speaking"\] #glow/);
  assert.match(html, /data-orb-state="idle"/);
});

// ------------------------------------------------------------- playback (echo guard)

test("playback tracker: started/ended once per reply", () => {
  const sent = [];
  const t = Audio.createPlaybackTracker((type, id) => sent.push([type, id]));
  t.started("a");
  t.started("a"); // duplicate start (e.g. play() resolved twice) is ignored
  t.ended("a");
  t.ended("a");
  assert.deepEqual(sent, [["playback_started", "a"], ["playback_ended", "a"]]);
  assert.equal(t.current, null);
});

test("playback tracker: interrupt and a new reply both end the previous one", () => {
  const sent = [];
  const t = Audio.createPlaybackTracker((type, id) => sent.push([type, id]));
  t.started("a");
  t.started("b"); // b interrupts a
  t.ended("a"); // stale: ignored
  t.interrupt(); // mute / stop
  t.interrupt();
  assert.deepEqual(sent, [
    ["playback_started", "a"],
    ["playback_ended", "a"],
    ["playback_started", "b"],
    ["playback_ended", "b"],
  ]);
});

test("playback tracker: ended without a start sends nothing", () => {
  const sent = [];
  const t = Audio.createPlaybackTracker((type, id) => sent.push([type, id]));
  t.ended("x");
  t.interrupt();
  assert.deepEqual(sent, []);
});
