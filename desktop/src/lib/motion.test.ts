import { afterEach, describe, expect, it, vi } from "vitest";

import { arrive, changesIn, fadeOut, isFresh } from "./motion";

const NOW = 1_000_000;
const calm = (matches: boolean) => vi.stubGlobal("matchMedia", () => ({ matches }));
const element = () => ({ animate: vi.fn(() => ({ onfinish: null as null | (() => void) })) });
afterEach(() => vi.unstubAllGlobals());

describe("a message", () => {
  it("is fresh for a moment, unless it was shown before", () => {
    expect(isFresh("a", NOW - 100, NOW, new Set())).toBe(true);
    expect(isFresh("a", NOW - 100, NOW, new Set(["a"]))).toBe(false);
    expect(isFresh("a", NOW - 60_000, NOW, new Set())).toBe(false);
    expect(isFresh("a", null, NOW, new Set())).toBe(false);
  });

  it("arrives once, also if its element is made anew", () => {
    calm(false);
    const [first, second] = [element(), element()];
    const message = { key: "once", at: Date.now(), role: "user" as const };
    arrive(first as unknown as Element, message);
    arrive(second as unknown as Element, message);
    expect(first.animate).toHaveBeenCalledTimes(1);
    expect(second.animate).not.toHaveBeenCalled();
  });

  it("does not move for somebody who wants less motion", () => {
    calm(true);
    const still = element();
    arrive(still as unknown as Element, { key: "calm", at: Date.now(), role: "assistant" });
    expect(still.animate).not.toHaveBeenCalled();
  });
});

describe("rows", () => {
  const places = (...ids: string[]) => new Map(ids.map((id, i) => [id, i * 35]));

  it("know how far they moved, and which one is new", () => {
    expect(changesIn(places("a", "b", "c"), places("c", "a", "b")))
      .toEqual([{ id: "c", from: 70 }, { id: "a", from: -35 }, { id: "b", from: -35 }]);
    expect(changesIn(places("a", "b"), places("new", "a", "b")).filter(({ from }) => from === null)).toEqual([{ id: "new", from: null }]);
    expect(changesIn(places("a", "b", "c"), places("a", "c"))).toEqual([{ id: "c", from: 35 }]);
  });

  it("stay where they are if nothing was there before, or it is another list", () => {
    expect(changesIn(new Map(), places("a", "b"))).toEqual([]);
    expect(changesIn(places("x"), places("a", "b", "c", "d"))).toEqual([]);
    expect(changesIn(places("a"), places("a"))).toEqual([]);
  });

  it("are gone after they have faded, or at once", () => {
    const after = vi.fn();
    calm(true);
    fadeOut(element() as unknown as Element, after);
    fadeOut(null, after);
    expect(after).toHaveBeenCalledTimes(2);
    calm(false);
    const row = element();
    fadeOut(row as unknown as Element, after);
    expect(after).toHaveBeenCalledTimes(2);
    row.animate.mock.results[0].value.onfinish!();
    expect(after).toHaveBeenCalledTimes(3);
  });
});
