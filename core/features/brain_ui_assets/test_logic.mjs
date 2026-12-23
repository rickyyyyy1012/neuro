// node --test core/features/brain_ui_assets/test_logic.mjs   (tests/test_brain_ui.py runs it if Node is installed)
import assert from "node:assert/strict";
import test from "node:test";

import * as logic from "./logic.mjs";

const node = (id, more = {}) => ({
  id, content: "Likes strong tea", topics: ["Drinks"], importance: 1.5, retrieve_count: 0, last_retrieved: null, ...more,
});

test("the first answer is not news", () => {
  assert.deepEqual(logic.diffNodes(null, [node("mem:1")]), { retrieved: [], added: [] });
});

test("new and used memories are found", () => {
  const known = new Map([node("mem:1"), node("mem:2"), node("mem:3", { retrieve_count: 2, last_retrieved: "a" })].map((n) => [n.id, n]));
  const now = [node("mem:1", { retrieve_count: 1 }), node("mem:2"), node("mem:3", { retrieve_count: 2, last_retrieved: "b" }), node("mem:4")];
  assert.deepEqual(logic.diffNodes(known, now), { retrieved: ["mem:1", "mem:3"], added: ["mem:4"] });
});

test("search looks at the text, the topics and the name", () => {
  for (const query of ["", "TEA", "tea strong", "drinks", "sam tea"]) assert.ok(logic.matches(node("a"), query, "Sam"), query);
  assert.ok(!logic.matches(node("a"), "tea coffee", "Sam"));
});

test("size follows importance and use", () => {
  assert.equal(logic.litSize(node("a", { importance: 1 })), 1.2);
  assert.equal(logic.litSize(node("a", { importance: 9 })), 2.5);
  assert.equal(logic.litSize(node("a", { importance: 5, retrieve_count: 1 })), 4);
});

test("related memories come once, relations first", () => {
  const nodes = new Map(["a", "b", "c"].map((id) => [id, node(id)]));
  const edges = [
    { from: "a", to: "b", type: "neighbour" }, { from: "c", to: "a", type: "neighbour" },
    { from: "b", to: "a", type: "relation", label: "leads to" }, { from: "a", to: "gone", type: "relation" },
  ];
  assert.deepEqual(logic.related("a", edges, nodes).map(({ node: n, how }) => [n.id, how]), [["b", "leads to"], ["c", "nearby"]]);
});

test("words", () => {
  const now = new Date(2026, 11, 23, 12, 0);
  const at = new Date(2026, 11, 23, 3, 0).toISOString();
  const line = (stats) => logic.statLine({ nodes: [], stats: { consolidation_last: at, ...stats } }, now);
  assert.equal(line({ facts_total: 81, people: 5, topics: 12, relations: 7 }), "81 memories · 5 people · 12 topics · 7 relations · last learned 03:00");
  assert.equal(line({ facts_total: 1, people: 1, topics: 1, relations: 0 }), "1 memory · 1 topic · last learned 03:00");
  assert.equal(line({ facts_total: 0, people: 0, topics: 0, relations: 0, consolidation_last: null }), "0 memories · 0 topics · last learned never");
  assert.equal(logic.formatWhen(new Date(2026, 10, 2, 9, 5).toISOString(), now), "2 Nov, 09:05");
  assert.equal(logic.formatWhen("nonsense"), "");
  assert.equal(logic.displayName("123456789", "123456789"), "guest …6789");
  assert.equal(logic.displayName("owner", "ricky"), "ricky");
  assert.equal(logic.cut("a  b\nc", 80), "a b c");
});

test("colours and random numbers", () => {
  assert.deepEqual(logic.hexToRgb("#FF0000"), [1, 0, 0]);
  assert.deepEqual(logic.hexToRgb(undefined), [1, 1, 1]);
  const [a, b] = [logic.seededRandom(7), logic.seededRandom(7)];
  for (let i = 0; i < 50; i += 1) {
    const value = a();
    assert.ok(value >= 0 && value < 1 && value === b());
  }
});

test("the last consolidation", () => {
  const events = [{ type: "diary", ts: "2026-12-23T10:00:00Z" }, { type: "consolidation", ts: "2026-12-22T03:00:00Z" }];
  assert.equal(logic.lastConsolidation(events), Date.parse("2026-12-22T03:00:00Z"));
  assert.equal(logic.lastConsolidation([]), 0);
});

test("ambient points fill a ball and fade towards its rim", () => {
  const random = logic.seededRandom(3);
  const radii = Array.from({ length: 4000 }, () => {
    const { at, r } = logic.pointInBall(random);
    assert.ok(r <= 1 && Math.abs(Math.hypot(...at) - r) < 1e-9);
    return r;
  });
  const inner = radii.filter((r) => r < 0.5).length / radii.length;
  assert.ok(Math.abs(inner - 0.125) < 0.03); // an eighth of the volume
  assert.equal(logic.ambientAlpha(0), 0.16);
  assert.ok(Math.abs(logic.ambientAlpha(1) - 0.024) < 1e-9);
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
