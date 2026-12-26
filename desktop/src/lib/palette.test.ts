import { describe, expect, it } from "vitest";

import { findMemories, findPages, MAX_MEMORIES, step } from "./palette";
import type { Fact } from "./types";

const PAGES = { chat: "Chat", brain: "Brain", memory: "Memory", backups: "Backups", settings: "Settings", status: "Status" };
const pages = (query: string) => findPages(PAGES, query).map(({ page }) => page);

const fact = (content: string, more: Partial<Fact> = {}): Fact => ({
  node_id: `mem:${content}`, content, speaker_id: "owner", created_at: null, updated_at: null, last_retrieved: null,
  retrieve_count: 0, importance: 1, category: null, topics: [], pinned: false, ...more,
});
const texts = (facts: Fact[], query: string) => findMemories(facts, query).map(({ text }) => text);

describe("findPages", () => {
  it("has all of them, in their order, without a query", () => {
    expect(pages("")).toEqual(Object.keys(PAGES));
    expect(pages("  ")).toEqual(Object.keys(PAGES));
  });
  it("finds by a part of the name, in any case", () => {
    expect(pages("MEM")).toEqual(["memory"]);
    expect(pages(" up ")).toEqual(["backups"]);
    expect(pages("zebra")).toEqual([]);
  });
  it("puts those first that begin with it", () => {
    expect(pages("s")).toEqual(["settings", "status", "backups"]);
    expect(pages("b")).toEqual(["brain", "backups"]);
  });
  it("does not take letters that are apart: “cat” is not Chat", () => {
    expect(pages("cat")).toEqual([]);
  });
});

describe("findMemories", () => {
  it("waits for the second letter", () => {
    const facts = [fact("Likes tea")];
    expect(texts(facts, "")).toEqual([]);
    expect(texts(facts, " t ")).toEqual([]);
    expect(texts(facts, "te")).toEqual(["Likes tea"]);
  });
  it("puts what was typed before its words, and words before parts of words", () => {
    const facts = [
      fact("An education in black", { importance: 5 }), fact("The cat is black", { importance: 3 }), fact("Has a black cat"),
    ];
    expect(texts(facts, "black  cat")).toEqual(["Has a black cat", "The cat is black", "An education in black"]);
  });
  it("puts the more important one first among equals", () => {
    expect(texts([fact("Tea at five"), fact("Tea with milk", { importance: 4 })], "tea")).toEqual(["Tea with milk", "Tea at five"]);
  });
  it("finds by topic too, after those that say it", () => {
    expect(texts([fact("Runs on Sundays", { topics: ["sport"], importance: 5 }), fact("Sport is fun")], "sport"))
      .toEqual(["Sport is fun", "Runs on Sundays"]);
  });
  it("knows where a word begins in other alphabets", () => {
    expect(texts([fact("Mag Blaubären", { importance: 5 }), fact("Sah einen Bären"), fact("Isst gern Äpfel")], "bären"))
      .toEqual(["Sah einen Bären", "Mag Blaubären"]);
    expect(texts([fact("Isst gern Äpfel")], "äp")).toEqual(["Isst gern Äpfel"]);
  });
  it("takes signs as they are", () => {
    expect(texts([fact("Writes C++ (at work)")], "c++ (")).toEqual(["Writes C++ (at work)"]);
    expect(texts([fact("Writes C")], ".*")).toEqual([]);
  });
  it("shows a few, each on one line", () => {
    const many = Array.from({ length: 20 }, (_, i) => fact(`Tea\nnumber ${i}`));
    const found = findMemories(many, "tea");
    expect(found).toHaveLength(MAX_MEMORIES);
    expect(new Set(found.map(({ id }) => id)).size).toBe(MAX_MEMORIES);
    expect(found.every(({ text, page }) => !text.includes("\n") && page === "memory")).toBe(true);
  });
});

describe("step", () => {
  it("goes round", () => {
    expect([step(0, 1, 3), step(2, 1, 3), step(0, -1, 3)]).toEqual([1, 0, 2]);
    expect(step(0, -1, 0)).toBe(0);
  });
});
