import { describe, expect, it } from "vitest";

import {
  ago, count, droppedLines, duration, factLabels, modelRows, number, parseTime, percent, quotaNote, searchFacts, searchTalks, share, shorten,
  sortFacts, withForgotten,
} from "./format";
import type { Fact, Talk } from "./types";

const NOW = Date.parse("2026-12-23T12:00:00Z");
const MINUTE = 60_000;
const HOUR = 60 * MINUTE;
const DAY = 24 * HOUR;

const fact = (id: number, more: Partial<Fact> = {}): Fact => ({
  node_id: `mem:${id}`, content: `fact ${id}`, speaker_id: "owner", created_at: null, updated_at: null, last_retrieved: null,
  retrieve_count: 0, importance: 1, category: null, topics: [], pinned: false, ...more,
});
const ids = (facts: Fact[]) => facts.map(({ node_id }) => Number(node_id.slice(4)));

describe("numbers", () => {
  it("groups thousands and keeps one decimal", () => {
    expect(number(12345)).toBe("12,345");
    expect(number(1.55)).toBe("1.6");
    expect(percent(0.724)).toBe("72%");
  });
  it("knows the plural", () => {
    expect([count(0, "chat"), count(1, "chat"), count(1200, "chat")]).toEqual(["0 chats", "1 chat", "1,200 chats"]);
    expect(count(2, "memory", "memories")).toBe("2 memories");
  });
});

describe("parseTime", () => {
  it("reads what Python writes", () => {
    expect(parseTime("2026-12-23T12:00:00+00:00")).toBe(NOW);
    expect(parseTime("2026-12-23T13:00:00.123456+01:00")).toBe(NOW + 123);
    expect(parseTime("2026-12-23T12:00:00Z")).toBe(NOW);
    expect(parseTime("2026-12-23 12:00:00+00:00")).toBe(NOW);
  });
  it("takes a time without a zone as UTC", () => {
    expect(parseTime("2026-12-23T12:00:00")).toBe(NOW);
    expect(parseTime("2026-12-23 12:00:00")).toBe(NOW);
  });
  it("gives null for nothing and for nonsense", () => {
    expect([null, undefined, "", "soon"].map(parseTime)).toEqual([null, null, null, null]);
  });
});

describe("ago", () => {
  it.each([
    [-5 * MINUTE, "just now"],
    [59_000, "just now"],
    [MINUTE, "1 minute ago"],
    [3 * HOUR + 59 * MINUTE, "3 hours ago"],
    [DAY, "1 day ago"],
    [6 * DAY, "6 days ago"],
    [7 * DAY, "1 week ago"],
    [30 * DAY, "4 weeks ago"],
    [31 * DAY, "1 month ago"],
    [364 * DAY, "11 months ago"],
    [365 * DAY, "1 year ago"],
    [800 * DAY, "2 years ago"],
  ])("%d ms is %s", (passed, text) => expect(ago(NOW - passed, NOW)).toBe(text));
});

describe("duration", () => {
  it.each([
    [-1, "less than a minute"],
    [5 * MINUTE, "5 min"],
    [2 * HOUR, "2 h"],
    [2 * HOUR + 5 * MINUTE, "2 h 5 min"],
    [3 * DAY + 20 * MINUTE, "3 d"],
    [3 * DAY + 4 * HOUR, "3 d 4 h"],
  ])("%d ms is %s", (ms, text) => expect(duration(ms)).toBe(text));
});

describe("meters", () => {
  it("fills between empty and full", () => {
    expect([share(41, 100), share(120, 100), share(-1, 100), share(5, 0)]).toEqual([0.41, 1, 0, 0]);
  });
  it("says when a quota gets short", () => {
    expect([79, 80, 100, 130].map((used) => quotaNote(used, 100))).toEqual(["", "nearly used up", "used up", "used up"]);
    expect(quotaNote(0, 0)).toBe("");
  });
  it("lists the models, and always the one that answers", () => {
    expect(modelRows({ requests: { a: 3, b: 40 }, model: "c" })).toEqual([
      { name: "b", used: 40, now: false }, { name: "a", used: 3, now: false }, { name: "c", used: 0, now: true },
    ]);
    expect(modelRows({ requests: { a: 3 }, model: "a" })).toEqual([{ name: "a", used: 3, now: true }]);
  });
});

describe("facts", () => {
  const facts = [
    fact(1, { content: "Likes BLACK coffee", category: "food", topics: ["morning", "food", "pinned"], created_at: "2026-12-01T00:00:00Z" }),
    fact(2, { content: "plays the piano", importance: 3, created_at: "2026-12-03T00:00:00Z", last_retrieved: "2026-12-04T00:00:00Z" }),
    fact(3, { content: "black cat", importance: 3, created_at: "2026-12-02T00:00:00Z", last_retrieved: "2026-12-20T00:00:00Z" }),
  ];
  it("shows each label once, and not the service's own", () => expect(factLabels(facts[0])).toEqual(["food", "morning"]));
  it("searches text, category and topics", () => {
    expect(ids(searchFacts(facts, "black"))).toEqual([1, 3]);
    expect(ids(searchFacts(facts, " MORNING  coffee "))).toEqual([1]);
    expect(ids(searchFacts(facts, "piano coffee"))).toEqual([]);
    expect(searchFacts(facts, "  ")).toBe(facts);
  });
  it("searches all notes on a conversation together", () => {
    const talks = [["A cat called Biscuit.", "Moving in May."], ["Moving is off."]].map((points, n) => (
      { id: `${n}`, start: "2026-12-20T12:00:00Z", end: null, exchanges: 5, points }));
    expect(searchTalks(talks, "moving CAT").map(({ id }) => id)).toEqual(["0"]);
    expect(searchTalks(talks, "moving")).toHaveLength(2);
  });
  it("keeps what was just forgotten in the list that is read again", () => {
    const talk = (id: string, day: number): Talk => ({ id, start: `2026-12-${day}T12:00:00Z`, end: null, exchanges: 5, points: [id] });
    const old = [talk("c", 22), talk("b", 21), talk("a", 20)];
    const names = (talks: Talk[]) => talks.map(({ id }) => id).join("");
    expect(names(withForgotten([talk("d", 23), old[0], old[2]], old, new Set(["b"])))).toBe("dcba");
    expect(names(withForgotten(old, old, new Set(["b"])))).toBe("cba"); // restored somewhere else
    expect(names(withForgotten([old[0]], old, new Set()))).toBe("c");
  });
  it("sorts, equal ones by age", () => {
    expect(ids(sortFacts(facts, "newest"))).toEqual([2, 3, 1]);
    expect(ids(sortFacts(facts, "importance"))).toEqual([2, 3, 1]);
    expect(ids(sortFacts(facts, "recalled"))).toEqual([3, 2, 1]);
  });
  it("can hold a changed fact in its place", () => {
    const boosted = [{ ...facts[0], importance: 5 }, facts[1], facts[2]];
    expect(ids(sortFacts(boosted, "importance"))).toEqual([1, 2, 3]);
    expect(ids(sortFacts(boosted, "importance", new Map([["mem:1", 1]])))).toEqual([2, 3, 1]);
  });
  it("shortens to one line", () => {
    expect(shorten("a\n b")).toBe("a b");
    expect(shorten("abcdef", 4)).toBe("abc…");
  });
});

describe("droppedLines", () => {
  it("counts what has moved out at the top", () => {
    expect(droppedLines(["a", "b", "c"], ["a", "b", "c"])).toBe(0);
    expect(droppedLines(["a", "b"], ["a", "b", "c"])).toBe(0);
    expect(droppedLines(["a", "b", "b", "c"], ["b", "c", "d"])).toBe(2);
    expect(droppedLines(["a", "b"], ["x", "y"])).toBe(2);
    expect(droppedLines([], ["x"])).toBe(0);
  });
});
