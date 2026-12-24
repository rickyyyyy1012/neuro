import { describe, expect, it } from "vitest";

import { byDay, changesNothing, chatChange, fileSize, fileTree, type TreeFolder } from "./backups";

describe("the file tree", () => {
  const tree = fileTree([
    { path: "vectors.db", size: 100 }, { path: "history/b.jsonl", size: 5 }, { path: "history/a.jsonl", size: 7 },
    { path: "a/b/c.md", size: 1 }, { path: "mood.json", size: 2 },
  ]);
  it("has folders first, each sorted by name", () => {
    expect(tree.map(({ name }) => name)).toEqual(["a", "history", "mood.json", "vectors.db"]);
    expect((tree[1] as TreeFolder).children.map(({ path }) => path)).toEqual(["history/a.jsonl", "history/b.jsonl"]);
  });
  it("adds up what is in a folder, also deeper down", () => {
    expect(tree[1]).toMatchObject({ size: 12, files: 2 });
    expect(tree[0]).toMatchObject({ size: 1, files: 1, children: [{ kind: "folder", path: "a/b", files: 1 }] });
  });
  it("can be empty", () => expect(fileTree([])).toEqual([]));
});

it("puts the backups of a day together", () => {
  // Times without a zone in Date are local, so this holds wherever the test runs.
  const at = (name: string, ...time: [number, number, number, number]) =>
    ({ name, kind: "backup", made_at: new Date(...time).toISOString(), size: 1, files: 1, chats: 1, memories: 1 }) as const;
  const found = byDay([at("c", 2026, 11, 24, 13), at("b", 2026, 11, 24, 0), at("a", 2026, 11, 23, 23), { ...at("x", 2026, 1, 1, 1), made_at: null }],
    new Date(2026, 11, 24, 15).getTime());
  expect(found.map(({ title, backups }) => [title, backups.map(({ name }) => name)])).toEqual(
    [["Today", ["c", "b"]], ["23 Dec 2026", ["a"]], ["Unknown day", ["x"]]]);
});

it("writes sizes", () => {
  expect([0, 1, 999, 1500, 999_949, 999_950, 3_411_443].map(fileSize)).toEqual(
    ["0 bytes", "1 byte", "999 bytes", "1.5 KB", "999.9 KB", "1 MB", "3.4 MB"]);
});

it("says what happens to a chat", () => {
  expect(chatChange({ action: "remove", lost: 2, back: 0 })).toBe("The whole chat goes, with 2 messages");
  expect(chatChange({ action: "add", lost: 0, back: 1 })).toBe("The chat comes back, with 1 message");
  expect(chatChange({ action: "overwrite", lost: 3, back: 0 })).toBe("Loses 3 messages");
  expect(chatChange({ action: "overwrite", lost: 3, back: 1 })).toBe("Loses 3 messages, gets 1 message back");
  expect(chatChange({ action: "overwrite", lost: 0, back: 0 })).toBe("Only its title or details change");
});

it("knows when a restore would change nothing", () => {
  expect(changesNothing({ files: [{ path: "a", action: "same" }, { path: "b", action: "keep" }] })).toBe(true);
  expect(changesNothing({ files: [{ path: "a", action: "same" }, { path: "b", action: "remove" }] })).toBe(false);
});
