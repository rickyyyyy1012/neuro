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

function rule(selector) {
  const i = css.indexOf(selector + " {");
  assert.ok(i >= 0, `missing CSS rule ${selector}`);
  return css.slice(i, css.indexOf("}", i));
}

test("state styles: listening/hearing cyan pulse, thinking violet slow pulse", () => {
  const listen = rule(':root[data-orb-state="listening"] #glow');
  const hear = rule(':root[data-orb-state="hearing"] #glow');
  const think = rule(':root[data-orb-state="thinking"] #glow');
  assert.match(listen, /--glow-color: var\(--state-listening\)/);
  assert.match(hear, /--glow-color: var\(--state-hearing\)/);
  assert.match(think, /--glow-color: var\(--state-thinking\)/);
  const dur = (r) => Number(/animation: \S+ ([\d.]+)s/.exec(r)[1]);
  assert.ok(dur(hear) < dur(listen), "hearing pulses faster than listening");
  assert.ok(dur(think) > dur(listen), "thinking is the slow pulse");
  for (const r of [listen, hear, think]) assert.match(r, /infinite/);
});

test("state colours come from the existing emotion palette", () => {
  const rgb = (s) => /rgba\((\d+), (\d+), (\d+)/.exec(s).slice(1).join(",");
  const varRgb = (name) => rgb(new RegExp(`--${name}: (rgba\\([^)]*\\))`).exec(css)[1]);
  assert.equal(varRgb("state-listening"), rgb(Emotions.glowColor("surprised")));
  assert.equal(varRgb("state-hearing"), rgb(Emotions.glowColor("surprised")));
  assert.equal(varRgb("state-thinking"), rgb(Emotions.glowColor("smug")));
});

test("speaking and idle keep the emotion glow (no override); proactive pulse survives states", () => {
  assert.ok(!css.includes('data-orb-state="speaking"'));
  assert.ok(!css.includes('data-orb-state="idle"'));
  assert.match(rule(":root[data-orb-state] #glow.pulse"), /soft-pulse/);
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
