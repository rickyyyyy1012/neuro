// Regression: a plain chat reply must still be dispatched, shown as a bubble and spoken
// after the Phase 4 additions (proactive / idle / settings / request_screenshot).
const test = require("node:test");
const assert = require("node:assert/strict");

const Ws = require("../renderer/ws_client.js");
const Messages = require("../renderer/messages.js");

const chatReply = { type: "reply", id: "r1", reply: "hi there", emotion: "happy", sfx: "pop", mood: {}, source: "chat" };

function deps() {
  const calls = [];
  return {
    calls,
    deps: {
      UI: {
        showError: (t) => calls.push(["error", t]),
        setSleep: () => calls.push(["sleep"]),
        setTheme: () => calls.push(["theme"]),
        setMuted: () => calls.push(["muted"]),
      },
      setBusy: (b) => calls.push(["busy", b]),
      dispatch: (d) => calls.push(["dispatch", d]),
      send: () => true,
      captureScreen: null,
      panel: null,
    },
  };
}

test("router: type reply (source chat) reaches the reply handler unchanged", () => {
  const { deps: d, calls } = deps();
  Ws.routeMessage(chatReply, d);
  assert.deepEqual(calls, [["busy", false], ["dispatch", chatReply]]);
});

test("router: a reply without a source field is still dispatched", () => {
  const { deps: d, calls } = deps();
  const bare = { type: "reply", id: "r2", reply: "ok" };
  Ws.routeMessage(bare, d);
  assert.deepEqual(calls.at(-1), ["dispatch", bare]);
});

test("router: interleaved Phase 4 messages do not swallow the reply", () => {
  const { deps: d, calls } = deps();
  for (const m of [
    { type: "settings", theme: "midnight", muted: false },
    { type: "idle", state: "awake" },
    chatReply,
    { type: "idle", state: "sleepy" },
  ]) Ws.routeMessage(m, d);
  assert.equal(calls.filter((c) => c[0] === "dispatch").length, 1);
  assert.deepEqual(calls.find((c) => c[0] === "dispatch")[1], chatReply);
});

test("bubble: a chat reply renders a plain bubble and is spoken", () => {
  assert.deepEqual(Messages.present(chatReply), { bubble: "hi there", kind: "", pulse: false, speak: true });
  assert.equal(Messages.isSpoken(chatReply), true);
});

test("bubble: a reply with no source still renders (not only proactive)", () => {
  const v = Messages.present({ type: "reply", id: "x", reply: "plain" });
  assert.equal(v.bubble, "plain");
  assert.equal(v.kind, "");
  assert.equal(v.speak, true);
});

test("bubble: proactive replies are styled, chat replies are not", () => {
  assert.deepEqual(Messages.present({ type: "proactive", id: "p", reply: "psst", source: "proactive" }), {
    bubble: "psst", kind: "proactive", pulse: true, speak: true,
  });
  assert.equal(Messages.present({ type: "reply", id: "p", reply: "psst", source: "proactive" }).kind, "proactive");
});

test("bubble: non-reply messages and empty replies", () => {
  for (const m of [null, {}, { type: "error", error: "x" }, { type: "idle", state: "awake" }, { type: "settings" }]) {
    assert.equal(Messages.present(m), null);
    assert.equal(Messages.isSpoken(m), false);
  }
  assert.deepEqual(Messages.present({ type: "reply", id: "e", reply: "" }), { bubble: null, kind: "", pulse: false, speak: false });
  assert.equal(Messages.isSpoken({ type: "reply", reply: "no id" }), false); // nothing to fetch from /tts
});
