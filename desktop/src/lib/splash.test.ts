import { describe, expect, it } from "vitest";

import { type Seen, splashAt } from "./splash";

const nothing: Seen = { connectedAt: null, skippedAt: null };

describe("splashAt", () => {
  it("waits a moment before it shows", () => {
    expect(splashAt(0, nothing)).toEqual({ phase: "hidden", awake: false, next: 250 });
    expect(splashAt(250, nothing)).toMatchObject({ phase: "shown", awake: false });
  });

  it("never shows when she is there at once, or when there is nothing to wait for", () => {
    for (const now of [200, 250, 400, 60_000]) {
      expect(splashAt(now, { ...nothing, connectedAt: 200 })).toMatchObject({ phase: "gone", next: null });
      expect(splashAt(now, { ...nothing, skippedAt: 200 })).toMatchObject({ phase: "gone", next: null });
    }
  });

  it("opens her eyes on connecting, and is gone within 750 ms", () => {
    const seen = { ...nothing, connectedAt: 3000 };
    expect(splashAt(2999, nothing)).toMatchObject({ phase: "shown", awake: false });
    expect(splashAt(3000, seen)).toMatchObject({ phase: "shown", awake: true });
    expect(splashAt(3500, seen)).toMatchObject({ phase: "leaving", awake: true });
    expect(splashAt(3750, seen)).toMatchObject({ phase: "gone", next: null });
  });

  it("leaves at once when it is skipped, with her eyes as they are", () => {
    expect(splashAt(2000, { ...nothing, skippedAt: 2000 })).toMatchObject({ phase: "leaving", awake: false });
    expect(splashAt(2100, { connectedAt: 2000, skippedAt: 2100 })).toMatchObject({ phase: "leaving", awake: true });
    expect(splashAt(2400, { ...nothing, skippedAt: 2000 }).phase).toBe("gone");
  });

  it("does not stay for a connection that comes while it leaves", () => {
    expect(splashAt(2300, { connectedAt: 2200, skippedAt: 2000 }).phase).toBe("gone");
  });

  it("leaves after 15 s in any case", () => {
    expect(splashAt(14_999, nothing)).toEqual({ phase: "shown", awake: false, next: 1 });
    expect(splashAt(15_000, nothing).phase).toBe("leaving");
    expect(splashAt(15_000, { ...nothing, connectedAt: 14_900 }).phase).toBe("leaving");
    expect(splashAt(15_500, nothing)).toMatchObject({ phase: "gone", next: null });
  });

  it("comes to its end by its own times alone", () => {
    for (const seen of [nothing, { ...nothing, connectedAt: 900 }, { ...nothing, skippedAt: 700 }]) {
      let now = Math.max(seen.connectedAt ?? 0, seen.skippedAt ?? 0);
      let looks = 0;
      for (let at = splashAt(now, seen); at.next !== null; at = splashAt(now, seen)) {
        expect(at.next).toBeGreaterThan(0);
        now += at.next;
        looks += 1;
      }
      expect(splashAt(now, seen).phase).toBe("gone");
      expect(looks).toBeLessThan(5);
    }
  });
});
