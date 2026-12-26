// node --test core/features/brain_ui_assets/test_logic.mjs   (tests/test_brain_ui.py runs it if Node is installed)
import assert from "node:assert/strict";
import test from "node:test";

import * as logic from "./logic.mjs";

const node = (id, more = {}) => ({
  id, content: "Likes strong tea", topics: ["Drinks"], importance: 1.5, retrieve_count: 0, last_retrieved: null, ...more,
});

test("a failed Undo can be tried again", () => {
  assert.equal(logic.undoFor("forget", "mem:1", true), "mem:1");
  assert.equal(logic.undoFor("forget", "mem:1", false), null);
  assert.equal(logic.undoFor("restore", "mem:1", true), null);
  assert.equal(logic.undoFor("restore", "mem:1", false), "mem:1");
  assert.equal(logic.undoFor("restore", "mem:1", false, "This memory has already changed."), null);
  assert.equal(logic.undoFor("pin", "mem:1", false), null);
});

test("the first answer is not news", () => {
  assert.deepEqual(logic.diffNodes(null, [node("mem:1")]), { retrieved: [], added: [] });
});

test("new and used memories are found", () => {
  const known = new Map([node("mem:1"), node("mem:2"), node("mem:3", { retrieve_count: 2, last_retrieved: "a" })].map((n) => [n.id, n]));
  const now = [node("mem:1", { retrieve_count: 1 }), node("mem:2"), node("mem:3", { retrieve_count: 2, last_retrieved: "b" }), node("mem:4")];
  assert.deepEqual(logic.diffNodes(known, now), { retrieved: ["mem:1", "mem:3"], added: ["mem:4"] });
});

test("search looks at the text, the topics, the group and the name", () => {
  for (const query of ["", "TEA", "tea strong", "drinks", "sam tea"]) assert.ok(logic.matches(node("a"), query, "Sam"), query);
  assert.ok(logic.matches(node("a", { group: "habits" }), "habits tea"));
  assert.ok(!logic.matches(node("a"), "tea coffee", "Sam"));
});

test("size follows importance", () => {
  assert.deepEqual([0, 1, 3, 5, 9].map((importance) => logic.discSize(node("a", { importance }))), [9, 9, 15.5, 22, 22]);
});

test("related memories come once, relations first", () => {
  const nodes = new Map(["a", "b", "c"].map((id) => [id, node(id)]));
  const edges = [
    { from: "a", to: "b", type: "neighbour" }, { from: "c", to: "a", type: "neighbour" },
    { from: "b", to: "a", type: "relation", label: "leads to" }, { from: "a", to: "gone", type: "relation" },
  ];
  assert.deepEqual(logic.related("a", edges, nodes).map(({ node: n, how }) => [n.id, how]), [["b", "leads to"], ["c", "nearby"]]);
});

test("the replay goes from memory to memory", () => {
  const at = (hour) => node(`h${hour}`, { created: new Date(Date.UTC(2026, 11, 1, hour)).toISOString() });
  const times = logic.memoryTimes([at(10), at(0), node("undated"), at(1)]);
  assert.equal(times.length, 3);
  const values = [0, 0.25, 0.5, 0.75, 1].map((share) => Math.round(logic.replayValue(times, share)));
  assert.deepEqual(values, [0, 5, 10, 55, 100]); // half the time for the first hour, half for the other nine
  assert.equal(logic.replayValue([], 0), 100);
  assert.equal(logic.replayValue([5, 5], 0), 100);
  assert.deepEqual([logic.replayMs(2), logic.replayMs(20), logic.replayMs(600)], [4000, 7000, 20000]);
});

test("what is new since the last visit", () => {
  const nodes = [node("a", { created: "2026-12-01T10:00:00Z" }), node("b", { created: "2026-12-02T10:00:00+02:00" }), node("undated")];
  assert.equal(logic.newestMemory(nodes), "2026-12-02T10:00:00+02:00");
  assert.deepEqual(logic.newSince(nodes, "2026-12-01T10:00:00Z"), ["b"]);
  assert.deepEqual(logic.newSince(nodes, "2026-12-02T08:00:00Z"), []);
  assert.deepEqual([logic.newSince(nodes, null), logic.newSince(nodes, "junk")], [[], []]);
  const now = new Date("2026-12-02T08:05:00Z");
  const line = logic.updateLine({ nodes, recent_events: [], stats: { consolidation_last: null } }, now, 1);
  assert.equal(line, "Last memory 5 min ago · 1 new since your last visit");
});

test("the last update", () => {
  const now = new Date(2026, 11, 23, 12, 0);
  const ago = (minutes) => new Date(now - minutes * 60000).toISOString();
  const data = (events, last = null) => ({
    nodes: [node("a", { created: ago(5), updated_at: ago(4) }), node("b", { created: ago(600), updated_at: ago(500) })],
    recent_events: events, stats: { consolidation_last: last },
  });
  assert.equal(logic.updateLine(data([]), now), "Last memory 5 min ago · Map updated 4 min ago");
  assert.equal(logic.updateLine(data([{ type: "consolidation", ts: ago(0) }, { type: "retrieval", ts: ago(1) }]), now),
    "Last memory 5 min ago · Map updated just now");
  assert.equal(logic.updateLine(data([{ type: "retrieval", ts: ago(0) }], ago(2)), now), "Last memory 5 min ago · Map updated 2 min ago");
  assert.equal(logic.updateLine({ nodes: [], recent_events: [], stats: { consolidation_last: ago(2) } }, now), "");
});

test("words", () => {
  const now = new Date(2026, 11, 23, 12, 0);
  const at = new Date(2026, 11, 23, 3, 0).toISOString();
  assert.equal(logic.statLine({ facts_total: 81, people: 5, relations: 7 }), "81 · 7 links · 5 people");
  assert.equal(logic.statLine({ facts_total: 1, people: 1, relations: 1 }), "1 · 1 link");
  assert.equal(logic.statLine({ facts_total: 0, people: 0, relations: 0 }), "0");
  assert.equal(logic.lastLearned({ nodes: [node("a", { created: "2026-12-01T00:00:00Z" }), node("b")], stats: { consolidation_last: at } }), at);
  assert.equal(logic.lastLearned({ nodes: [], stats: { consolidation_last: null } }), null);
  assert.equal(logic.formatWhen(new Date(2026, 10, 2, 9, 5).toISOString(), now), "2 Nov, 09:05");
  assert.equal(logic.formatWhen("nonsense"), "");
  assert.equal(logic.formatAgo("nonsense", now), "");
  assert.equal(logic.formatAgo(at, now), "03:00");
  assert.equal(logic.displayName("123456789", "123456789"), "guest …6789");
  assert.equal(logic.displayName("owner", "ricky"), "ricky");
  assert.equal(logic.cut("a  b\nc", 80), "a b c");
});

test("colours", () => {
  assert.deepEqual(logic.hexToRgb("#FF0000"), [1, 0, 0]);
  assert.deepEqual(logic.hexToRgb(undefined), [1, 1, 1]);
});

test("Enter opens the best match", () => {
  const nodes = [
    node("words", { content: "Tea, very strong", importance: 5 }), node("low"), node("high", { importance: 3 }),
    node("fresh", { importance: 3, last_retrieved: "2026-12-23T10:00:00Z" }), node("other", { content: "Has a cat", topics: [], importance: 5 }),
  ];
  assert.equal(logic.bestMatch(nodes, " Strong tea "), "fresh");
  assert.equal(logic.bestMatch(nodes, "sam cat", () => "Sam"), "other");
  assert.equal(logic.bestMatch(nodes, "coffee"), null);
  assert.equal(logic.bestMatch(nodes, "  "), null);
});

test("the timeline goes from the oldest to the newest memory", () => {
  const at = (day) => `2026-12-${day}T00:00:00Z`;
  const nodes = [node("b", { created: at(11) }), node("a", { created: at("01") }), node("c", { created: at(21) }), node("?", { created: null }), node("x", { created: "nonsense" })];
  const range = logic.timeRange(nodes);
  assert.deepEqual(range, { from: Date.parse(at("01")), to: Date.parse(at(21)) });
  const shown = (value) => nodes.filter((n) => logic.isBefore(n, logic.cutoffAt(range, value))).map((n) => n.id).join("");
  assert.deepEqual([0, 49, 50, 99, 100].map(shown), ["a?x", "a?x", "ba?x", "ba?x", "bac?x"]);
  assert.equal(shown(-5), "a?x");
  assert.ok(logic.isBefore(node("later", { created: "2027-01-01T00:00:00Z" }), logic.cutoffAt(range, 100))); // one that comes in later
});

test("a timeline with one memory, equal dates or no dates hides nothing", () => {
  const one = node("a", { created: "2026-12-01T00:00:00Z" });
  for (const nodes of [[one], [one, { ...one, id: "b" }], [node("a"), node("b", { created: "" })], []]) {
    const range = logic.timeRange(nodes);
    for (const value of [0, 50, 100]) assert.ok(nodes.every((n) => logic.isBefore(n, logic.cutoffAt(range, value))));
  }
  assert.equal(logic.timeRange([node("a")]), null);
});

test("the lines of the mood are a day wide and end at the newest point", () => {
  const box = { width: 208, height: 48 }; // 200 by 40 without the edge
  const at = (hour, energy, mischief) => ({ ts: new Date(Date.UTC(2026, 11, 22, hour)).toISOString(), energy, mischief });
  assert.deepEqual(logic.moodLines([at(0, 0, 1), at(12, 0.5, 0.25), at(24, 1, 0)], box), {
    energy: [[4, 44], [104, 24], [204, 4]], mischief: [[4, 4], [104, 34], [204, 44]],
  });
  const short = logic.moodLines([at(18, 0.5, 0.5), at(24, 0.5, 0.5)], box);
  assert.deepEqual(short.energy, [[154, 24], [204, 24]]); // the same scale with less to show
  for (const few of [undefined, null, [], [at(1, 0.5, 0.5)]]) assert.equal(logic.moodLines(few, box), null);
});

test("the strongest reason to be dim wins", () => {
  const why = { later: false, others: false, unmatched: false };
  assert.equal(logic.shadeOf(why), 1);
  assert.equal(logic.shadeOf(why, 0.7), 0.7);
  assert.equal(logic.shadeOf({ ...why, unmatched: true }, 0.7), 0.15);
  assert.equal(logic.shadeOf({ ...why, unmatched: true, others: true }), 0.08);
  assert.equal(logic.shadeOf({ later: true, others: true, unmatched: true }), 0.06);
});

test("a group is seen as a whole", () => {
  assert.deepEqual(logic.lobeView([[1, 2, 3]]), { x: 1, y: 2, z: 3, distance: 0.85 });
  const { x, y, z, distance } = logic.lobeView([[-0.3, 0, 0], [0.3, 0, 0], [0, 0, 0]]);
  assert.deepEqual([x, y, z], [0, 0, 0]);
  assert.ok(distance > 1 && distance < 1.7);
});

test("one Esc undoes one layer", () => {
  const open = { confirming: true, zoomed: true, drawer: true, focus: true, group: "pets", query: "tea", timeline: true };
  const order = [];
  for (let layer = logic.topLayer(open); layer; layer = logic.topLayer(open)) {
    order.push(layer);
    open[layer] = false;
  }
  assert.deepEqual(order, ["confirming", "zoomed", "drawer", "focus", "group", "query", "timeline"]);
});
