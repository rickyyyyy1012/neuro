import { afterEach, describe, expect, it, vi } from "vitest";

import { keep, readKept } from "./kept";

const NOTHING = { openId: undefined, drafts: {}, labels: {}, outgoing: [] };
const storage = (values: Record<string, string> = {}) => {
  vi.stubGlobal("localStorage", {
    getItem: (key: string) => values[key] ?? null,
    setItem: (key: string, value: string) => void (values[key] = value),
  });
  return values;
};
afterEach(() => vi.unstubAllGlobals());

describe("what the chat page keeps", () => {
  it("comes back as it was", () => {
    storage();
    const label = { role: "user" as const, at: 7, hash: "x", via: "Discord", speaker: "Sam" };
    const message = { requestId: "one", chatId: null, text: "hi", at: 7, state: "failed" as const, problem: "busy" };
    keep("open", "2026-12-23-1200");
    keep("drafts", { "": "half a sent" });
    keep("labels", { a: [label] });
    keep("outgoing", [message]);
    expect(readKept()).toEqual({ openId: "2026-12-23-1200", drafts: { "": "half a sent" }, labels: { a: [label] }, outgoing: [message] });
  });

  it("is nothing at first, or if it is damaged", () => {
    storage();
    expect(readKept()).toEqual(NOTHING);
    storage({ "neuro.chat.drafts": "{", "neuro.chat.labels": "[1]", "neuro.chat.outgoing": "null" });
    expect(readKept()).toEqual(NOTHING);
    storage({
      "neuro.chat.drafts": '{"a": 1, "b": "text"}', "neuro.chat.labels": '{"a": [{"at": "7"}], "b": 3}', "neuro.chat.outgoing": '[{"text": "x"}, 4]',
    });
    expect(readKept()).toEqual({ ...NOTHING, drafts: { b: "text" } });
  });

  it("does not stop the page where nothing can be stored", () => {
    const refuse = () => { throw new Error("denied"); };
    vi.stubGlobal("localStorage", { getItem: refuse, setItem: refuse });
    expect(readKept()).toEqual(NOTHING);
    expect(() => keep("drafts", {})).not.toThrow();
  });
});
