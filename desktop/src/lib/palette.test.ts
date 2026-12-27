import { describe, expect, it } from "vitest";

import { findActions, findChats, findMemories, findPages, findSettings, MAX_CHATS, MAX_MEMORIES, MAX_SETTINGS, step } from "./palette";
import type { ChatInfo, Fact, SettingSection } from "./types";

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

describe("findActions", () => {
  it("shows quick actions when query is empty", () => {
    expect(findActions("").map((row) => row.target)).toEqual(["new", "forgotten", "talks"]);
  });
  it("filters actions by words", () => {
    expect(findActions("forgot").map((row) => row.target)).toEqual(["forgotten"]);
    expect(findActions("new chat").map((row) => row.target)).toEqual(["new"]);
    expect(findActions("zebra")).toEqual([]);
  });
});

describe("findChats", () => {
  const chats: ChatInfo[] = [
    { chat_id: "c1", title: "Companion", updated_at: "2026-12-26T10:00:00Z", message_count: 12 },
    { chat_id: "c2", title: "Weekend plans", updated_at: "2026-12-27T08:00:00Z", message_count: 1 },
    { chat_id: "c3", title: "Debugging plans", updated_at: "2026-12-25T08:00:00Z", message_count: 5 },
  ];
  it("waits for the second letter", () => {
    expect(findChats(chats, "c")).toEqual([]);
  });
  it("finds chats by title and sets target + message hint", () => {
    const found = findChats(chats, "plans");
    expect(found.map((row) => row.target)).toEqual(["c2", "c3"]);
    expect(found[0].hint).toBe("1 msg");
    expect(found[1].hint).toBe("5 msgs");
  });
  it("caps results at MAX_CHATS", () => {
    const many = Array.from({ length: 12 }, (_, i) => ({
      chat_id: `id-${i}`, title: `Chat ${i}`, updated_at: "", message_count: i,
    }));
    expect(findChats(many, "chat")).toHaveLength(MAX_CHATS);
  });
});

describe("findSettings", () => {
  const sections: SettingSection[] = [
    {
      name: "model",
      title: "Model",
      fields: [
        { key: "default", label: "Default model", help: "Primary Gemini model", type: "string", value: "", restart: ["none"], read_only: false },
        { key: "thinking_level", label: "Thinking level", help: "How long it thinks", type: "string", value: "MEDIUM", restart: ["none"], read_only: false },
      ],
    },
    {
      name: "backup",
      title: "Backups",
      fields: Array.from({ length: 8 }, (_, i) => ({
        key: `opt_${i}`, label: `Backup option ${i}`, help: "Backup help", type: "boolean" as const, value: true, restart: ["none" as const], read_only: false,
      })),
    },
  ];
  it("waits for the second letter", () => {
    expect(findSettings(sections, "m")).toEqual([]);
  });
  it("matches label/help and returns section hint and target id", () => {
    const found = findSettings(sections, "thinking");
    expect(found).toHaveLength(1);
    expect(found[0].target).toBe("model.thinking_level");
    expect(found[0].hint).toBe("Model");
  });
  it("caps results at MAX_SETTINGS", () => {
    expect(findSettings(sections, "backup")).toHaveLength(MAX_SETTINGS);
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
  it("shows a few, each on one line, with category or topic hint", () => {
    const many = Array.from({ length: 20 }, (_, i) => fact(`Tea\nnumber ${i}`, { category: "food" }));
    const found = findMemories(many, "tea");
    expect(found).toHaveLength(MAX_MEMORIES);
    expect(new Set(found.map(({ id }) => id)).size).toBe(MAX_MEMORIES);
    expect(found.every(({ text, page, hint }) => !text.includes("\n") && page === "memory" && hint === "food")).toBe(true);
  });
});

describe("step", () => {
  it("goes round", () => {
    expect([step(0, 1, 3), step(2, 1, 3), step(0, -1, 3)]).toEqual([1, 0, 2]);
    expect(step(0, -1, 0)).toBe(0);
  });
});
