import { afterEach, describe, expect, it, vi } from "vitest";

import {
  afterSave, changesOf, type Draft, edited, editable, fieldIn, filtered, isFirst, keySavedText, keyStateText, listed, matches,
  merged, nameOf, ordered, parse, patched, patchOf, readable, rebased, restartLabel, restartsOf, savedText, search, shown, store, toRaw,
  without,
} from "./settings";
import type { SettingField, Settings, SettingSection } from "./types";

const field = (key: string, value: SettingField["value"], more: Partial<SettingField> = {}): SettingField => ({
  key, label: key, type: "string", value, help: "", restart: ["none"], read_only: false, ...more,
});
const section = (name: string, ...fields: SettingField[]): SettingSection => ({ name, title: name, fields });

const topK = field("retrieval_top_k", 5, { label: "Facts per reply", type: "integer", min: 1, max: 50 });
const settings = (): Settings => ({
  sections: [
    { name: "app", title: "App", fields: [field("name", "neuro-chat", { label: "Name", read_only: true })] },
    {
      name: "memory", title: "Memory", fields: [
        field("enabled", true, { label: "Enabled", type: "boolean" }), topK,
        field("embedding_model", "small", { label: "Embedding model", restart: ["service"], help: "Turns text into numbers." }),
      ],
    },
    {
      name: "discord", title: "Discord", fields: [
        field("enabled", true, { label: "Enabled", type: "boolean", restart: ["bot"] }),
        field("guild_id", "123456789012345678", { label: "Server", restart: ["bot"], read_only: true }),
        field("phrases", ["see my screen"], { label: "Phrases", type: "string_list" }),
        field("channels", { "1": "Companion" }, { label: "Channels", type: "string_map" }),
      ],
    },
    { name: "model", title: "Model", fields: [field("default", "flash", { label: "Model" })] },
  ],
  keys: {
    gemini: { stored: true, source: "keyring" }, fish: { stored: false, source: null },
    discord: { stored: false, source: null }, langsearch: { stored: false, source: null },
  },
  restart_required: [], hot_reloadable: [], writable: true,
});
const draftOf = (edits: Record<string, [raw: string | boolean, base: SettingField["value"]]>): Draft =>
  Object.fromEntries(Object.entries(edits).map(([id, [raw, base]]) => [id, { raw, base }]));

describe("order", () => {
  it("puts what is changed most first, and leaves the rest as it came", () => {
    const names = ["app", "memory", "ui", "memory.summaries", "tts_say", "discord", "tts", "model"].map((name) => section(name));
    expect(ordered(names).map(({ name }) => name))
      .toEqual(["model", "memory", "memory.summaries", "tts", "discord", "app", "ui", "tts_say"]);
    expect(isFirst(section("memory.summaries"))).toBe(true);
    expect(isFirst(section("tts_say"))).toBe(false);
  });
});

describe("search", () => {
  const found = (query: string) =>
    search(settings().sections, query).flatMap(({ name, fields }) => fields.map(({ key }) => `${name}.${key}`));

  it("looks at labels, keys, help and the section, for every word", () => {
    expect(found("facts per")).toEqual(["memory.retrieval_top_k"]);
    expect(found("TOP_K")).toEqual(["memory.retrieval_top_k"]);
    expect(found("numbers")).toEqual(["memory.embedding_model"]);
    expect(found("discord enabled")).toEqual(["discord.enabled"]);
    expect(found("memory.enabled")).toEqual(["memory.enabled"]);
    expect(found("discord nothing")).toEqual([]);
  });
  it("shows everything without a query", () => {
    expect(found("  ")).toHaveLength(9);
    expect(matches("", "x")).toBe(true);
  });
  it("leaves sections out that have no field left", () => {
    expect(filtered(settings().sections, ({ key }) => key === "default").map(({ name }) => name)).toEqual(["model"]);
  });
});

describe("parse", () => {
  const whole = field("n", 5, { type: "integer", min: 1, max: 50 });
  const number = field("n", 0.5, { type: "number", min: 0 });

  it("reads numbers", () => {
    expect(parse(whole, " 7 ")).toEqual({ value: 7 });
    expect(parse(number, "0.25")).toEqual({ value: 0.25 });
    expect(parse(number, ".5")).toEqual({ value: 0.5 });
    expect(parse(number, "300")).toEqual({ value: 300 });
    expect(parse({ ...number, min: undefined }, "-1.5")).toEqual({ value: -1.5 });
  });
  it.each(["", " ", "x", "5x", "1.5", "1e3", "0x10", "0", "51", "-3", "9".repeat(20)])("refuses %j as a whole number", (raw) => {
    expect(parse(whole, raw)).toEqual({ error: "Enter a whole number from 1 to 50." });
  });
  it.each(["", ".", "-0.1", "Infinity", "NaN", "1e3"])("refuses %j as a number", (raw) => {
    expect(parse(number, raw)).toEqual({ error: "Enter a number, at least 0." });
  });
  it("says what is wrong with a comma", () => {
    expect(parse(number, "0,5").error).toBe("Enter a number, at least 0. Use a point, not a comma.");
  });
  it("names only the limits that there are", () => {
    expect(parse(field("n", 1, { type: "integer" }), "").error).toBe("Enter a whole number.");
    expect(parse(field("n", 1, { type: "number", max: 9 }), "10").error).toBe("Enter a number, at most 9.");
    expect(parse(field("n", 1, { type: "integer" }), "99999999999999999999").error).toBe("Enter a whole number.");
  });
  it("reads lists line by line, and leaves a long text as it is", () => {
    expect(parse(field("l", [], { type: "string_list" }), " a \n\n b b\n")).toEqual({ value: ["a", "b b"] });
    expect(parse(field("l", ["a"], { type: "string_list" }), "\n")).toEqual({ value: [] });
    expect(parse(field("t", "", { type: "text" }), " a\n")).toEqual({ value: " a\n" });
    expect(parse(field("s", "0"), " 1234567890123456789 ")).toEqual({ value: "1234567890123456789" });
    expect(parse(field("b", true, { type: "boolean" }), false)).toEqual({ value: false });
  });
  it("gives the control back what it was given", () => {
    const values = { boolean: true, string: "a", string_list: ["a", "b"], number: 0.08, integer: 300 };
    for (const [type, value] of Object.entries(values)) {
      expect(parse(field("x", value, { type: type as SettingField["type"] }), toRaw(value))).toEqual({ value });
    }
  });
});

describe("draft", () => {
  it("counts only what differs, and builds the patch from it", () => {
    const loaded = settings();
    const draft = draftOf({
      "discord.phrases": ["see my screen\nlook here", ["see my screen"]],
      "memory.retrieval_top_k": ["8", 5],
      "memory.enabled": [true, true],
      "model.default": ["flash ", "flash"],
    });
    const changes = changesOf(loaded, draft);
    expect(changes.map(({ id }) => id)).toEqual(["memory.retrieval_top_k", "discord.phrases"]); // as on the page
    expect(patchOf(changes)).toEqual({
      memory: { retrieval_top_k: 8 }, discord: { phrases: ["see my screen", "look here"] },
    });
  });
  it("counts an invalid value as a change that is not sent", () => {
    const changes = changesOf(settings(), draftOf({ "memory.retrieval_top_k": ["", 5], "memory.enabled": [false, true] }));
    expect(changes.map(({ parsed }) => parsed.error)).toEqual([undefined, "Enter a whole number from 1 to 50."]);
    expect(patchOf(changes)).toEqual({ memory: { enabled: false } });
  });
  it("never changes what is read-only, unknown, or a map", () => {
    const draft = draftOf({ "app.name": ["x", "neuro-chat"], "gone.field": ["x", ""], "discord.channels": ["x", {}] });
    expect(changesOf(settings(), draft)).toEqual([]);
    expect(rebased(draft, settings())).toEqual({});
    expect(editable(field("c", {}, { type: "string_map" }))).toBe(false);
  });
  it("remembers the value of the first edit, and forgets a single field", () => {
    const draft = edited(edited({}, "a.b", "1", 5), "a.b", "12", 7);
    expect(draft).toEqual({ "a.b": { raw: "12", base: 5 } });
    expect(without(draft, "a.b")).toEqual({});
  });
  it("survives a file that was changed meanwhile", () => {
    const loaded = patched(settings(), { memory: { retrieval_top_k: 9, embedding_model: "large" } });
    const draft = draftOf({
      "memory.retrieval_top_k": ["8", 5], // another value than the one in the file
      "memory.embedding_model": ["large", "small"], // the same change was made there
      "memory.enabled": [true, true], // taken back
      "model.default": ["pro", "flash"],
    });
    expect(Object.keys(rebased(draft, loaded))).toEqual(["memory.retrieval_top_k", "model.default"]);
    expect(rebased(draft, loaded)["memory.retrieval_top_k"].base).toBe(5);
  });
  it("keeps an invalid value over a reload", () => {
    const draft = draftOf({ "memory.retrieval_top_k": ["", 5] });
    expect(rebased(draft, settings())).toEqual(draft);
  });
  it("lets go of what was saved, but not of what was typed since", () => {
    const sent = draftOf({ "memory.retrieval_top_k": ["8", 5], "model.default": ["pro", "flash"] });
    const now = { ...sent, ...draftOf({ "model.default": ["pro 2", "flash"], "memory.enabled": [false, true] }) };
    expect(afterSave(now, sent, { memory: { retrieval_top_k: 8 }, model: { default: "pro" } }))
      .toEqual(draftOf({ "model.default": ["pro 2", "pro"], "memory.enabled": [false, true] }));
  });
  it("puts a patch into the settings", () => {
    const [, memory] = patched(settings(), { memory: { enabled: false } }).sections;
    expect(memory.fields.map(({ value }) => value)).toEqual([false, 5, "small"]);
  });
});

describe("a refusal of the service", () => {
  const loaded = settings();
  it("belongs to the field it names", () => {
    const patch = { memory: { retrieval_top_k: 0, enabled: true }, discord: { enabled: false } };
    expect(fieldIn("memory.retrieval_top_k must be at least 1.", loaded, patch)).toBe("memory.retrieval_top_k");
    expect(fieldIn("retrieval_top_k must be at least 1", loaded, patch)).toBe("memory.retrieval_top_k");
    expect(fieldIn("'Facts per reply' must be at least 1", loaded, patch)).toBe("memory.retrieval_top_k");
    expect(fieldIn("discord.enabled: true or false", loaded, patch)).toBe("discord.enabled");
    expect(fieldIn("app.name cannot be changed", loaded, patch)).toBe("app.name");
  });
  it("belongs to none if it names none, or more than one could be meant", () => {
    expect(fieldIn("config.toml could not be written", loaded, { model: { default: "x" } })).toBeNull();
    expect(fieldIn("enabled must be true or false", loaded, { memory: { enabled: true }, discord: { enabled: true } })).toBeNull();
    expect(fieldIn("xmemory.enabled_at", loaded, { memory: { enabled: true } })).toBeNull();
  });
  it("uses the names from the page", () => {
    expect(readable("memory.retrieval_top_k (0) must not be more than memory.enabled", loaded.sections))
      .toBe('"Facts per reply" (0) must not be more than "Enabled"');
    expect(readable("config.toml could not be written (3.5 MB).", loaded.sections)).toBe("config.toml could not be written (3.5 MB).");
  });
});

describe("texts", () => {
  const { sections } = settings();
  it("names who has to be started again after a save", () => {
    const restarts = restartsOf({ restart_targets: { bot: ["discord.enabled"], service: ["memory.embedding_model"] } }, sections);
    expect(savedText(restarts)).toBe("Saved. Restart required: service (Memory: Embedding model), bot (Discord: Enabled).");
    expect(savedText(restartsOf({ restart_targets: {} }, sections))).toBe("Saved.");
    // The service, which everything else talks to, has the new value then.
    expect(savedText({ terminal: ["Model"] })).toBe("Saved. A terminal chat that is open still has the old values.");
  });
  it("shortens long lists", () => {
    expect(listed(["a", "b", "c", "d"])).toBe("a, b, c, d");
    expect(listed(["a", "b", "c", "d", "e"])).toBe("a, b, c and 2 more");
  });
  it("adds up what waits for a restart", () => {
    expect(merged({ bot: ["a"] }, { bot: ["a", "b"], service: ["c"], terminal: [] })).toEqual({ service: ["c"], bot: ["a", "b"] });
  });
  it("names a field with its section, unless they are called the same", () => {
    expect(nameOf("memory.embedding_model", sections)).toBe("Memory: Embedding model");
    expect(nameOf("model.default", sections)).toBe("Model");
    expect(nameOf("new.thing", sections)).toBe("new.thing");
  });
  it("labels the fields that need a restart", () => {
    expect(restartLabel({ restart: ["none"] })).toBe("");
    expect(restartLabel({ restart: ["bot", "service"] })).toBe("restart service, bot");
  });
  it("shows an old value if it is short", () => {
    expect([true, "", 0.5, "x".repeat(41), "a\nb", ["a"]].map(shown)).toEqual(["on", "empty", "0.5", null, null, null]);
  });
  it("says where a key is, and when a new one counts", () => {
    expect(keyStateText({ stored: false, source: null })).toBe("Not stored");
    expect(keyStateText({ stored: true, source: "keyring" })).toBe("Stored");
    expect(keyStateText({ stored: true, source: "environment" })).toContain("wins");
    expect(keySavedText("gemini", { stored: true, source: "keyring" })).toBe("Gemini key: stored. Restart required: service.");
    expect(keySavedText("fish", { stored: true, source: "keyring" })).toBe("Fish Audio key: stored.");
    expect(keySavedText("discord", { stored: true, source: "environment" })).toContain("still wins");
    expect(keySavedText("new", { stored: true, source: "keyring" })).toBe("new: stored.");
  });
});

describe("store", () => {
  afterEach(() => store.set(() => ({ settings: null, draft: {}, restarts: {} })));

  it("keeps the draft and tells who listens", () => {
    const listener = vi.fn();
    const stop = store.subscribe(listener);
    store.set((old) => ({ draft: edited(old.draft, "a.b", "1", 0) }));
    stop();
    store.set((old) => ({ draft: edited(old.draft, "a.c", "1", 0) }));
    expect(listener).toHaveBeenCalledTimes(1);
    expect(Object.keys(store.get().draft)).toEqual(["a.b", "a.c"]);
    expect(store.get().settings).toBeNull();
  });
});
