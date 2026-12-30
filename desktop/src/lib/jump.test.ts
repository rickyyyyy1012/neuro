import { createElement } from "react";
import { renderToStaticMarkup } from "react-dom/server";
import { describe, expect, it } from "vitest";

import { FieldRow } from "../pages/SettingsPage";
import { findActions, findMemories, findSettings, memoryOf, placeOf } from "./palette";
import type { Fact, SettingField } from "./types";

describe("where a row of the palette leads", () => {
  const [newChat] = findActions("new chat");

  it("is a place on its page, and the same one again is a new jump", () => {
    const first = placeOf(newChat, 1);
    expect(first).toEqual({ page: "chat", jump: { target: "new", seq: 1 } });
    expect(placeOf(newChat, 2).jump).not.toEqual(first.jump);
  });

  it("is only the page if that is all it names, without the jump from before", () => {
    expect(placeOf({ page: "memory" }, 3)).toEqual({ page: "memory", jump: null });
  });
});

describe("a memory in the palette", () => {
  const fact: Fact = {
    node_id: "mem:owner:1", content: "Likes tea", speaker_id: "owner", created_at: null, updated_at: null, last_retrieved: null,
    retrieve_count: 0, importance: 1, category: null, topics: [], pinned: false,
  };

  it("leads to that memory, which is not mistaken for a list", () => {
    const [row] = findMemories([fact], "tea");
    expect(memoryOf(row.target ?? "")).toBe("mem:owner:1");
    expect(findActions("").map(({ target }) => memoryOf(target!))).toEqual([null, null, null]);
  });
});

describe("a setting in the palette", () => {
  const field = (key: string, more: Partial<SettingField>): SettingField =>
    ({ key, label: `Field ${key}`, type: "string", value: "x", help: "", restart: [], read_only: false, ...more });
  const nothing = () => {};
  const html = (id: string, one: SettingField, locked: boolean) => renderToStaticMarkup(createElement(
    FieldRow, { id, field: one, edit: undefined, change: undefined, refused: null, locked, onEdit: nothing, onUndo: nothing }));

  it("is there to go to, also when it is read-only or nothing can be saved", () => {
    const fixed = [
      field("text", { read_only: true }), field("empty", { read_only: true, value: "" }), field("none", { type: "string_map", value: {} }),
      field("map", { type: "string_map", value: { a: "1" } }),
    ];
    const rows = findSettings([{ name: "discord", title: "Discord", fields: fixed }], "field");
    expect(rows).toHaveLength(fixed.length);
    rows.forEach(({ target }, at) => {
      // It takes the focus too, or the page scrolls there and Tab begins somewhere else.
      expect(html(target!, fixed[at], false)).toMatch(new RegExp(`id="setting-${target}"[^>]* tabindex="-1"`));
    });
    expect(html("model.name", field("name", {}), true)).toContain('id="setting-model.name"');
    expect(html("model.name", field("name", {}), false)).toContain('id="setting-model.name"');
  });
});
