import { describe, expect, it } from "vitest";

import { inWords, nextReset } from "./quota";

const MINUTE = 60_000;
const HOUR = 60 * MINUTE;

const next = (now: string) => nextReset(new Date(now)).toISOString().replace(":00.000Z", "Z");

describe("the next midnight in Los Angeles", () => {
  it("is at 8:00 UTC in winter and at 7:00 UTC in summer", () => {
    expect(next("2026-01-15T12:00:00Z")).toBe("2026-01-16T08:00Z");
    expect(next("2026-07-15T12:00:00Z")).toBe("2026-07-16T07:00Z");
  });

  it("goes by the date there, not by that in UTC", () => {
    expect(next("2026-01-16T03:00:00Z")).toBe("2026-01-16T08:00Z");
    expect(next("2026-07-16T03:00:00Z")).toBe("2026-07-16T07:00Z");
  });

  it("changes at midnight", () => {
    expect(next("2026-01-16T07:59:00Z")).toBe("2026-01-16T08:00Z");
    expect(next("2026-01-16T07:59:59.999Z")).toBe("2026-01-16T08:00Z");
    expect(next("2026-01-16T08:00:00Z")).toBe("2026-01-17T08:00Z");
    expect(next("2026-01-16T08:01:00Z")).toBe("2026-01-17T08:00Z");
    expect(next("2026-07-16T06:59:00Z")).toBe("2026-07-16T07:00Z");
    expect(next("2026-07-16T07:01:00Z")).toBe("2026-07-17T07:00Z");
  });

  it("is right on the day when summer time begins, which has 23 hours", () => {
    expect(next("2026-03-08T07:59:00Z")).toBe("2026-03-08T08:00Z");
    expect(next("2026-03-08T08:01:00Z")).toBe("2026-03-09T07:00Z");
    expect(next("2026-03-08T09:59:00Z")).toBe("2026-03-09T07:00Z"); // the last minute before the change
    expect(next("2026-03-08T10:00:00Z")).toBe("2026-03-09T07:00Z");
    expect(next("2026-03-09T06:59:00Z")).toBe("2026-03-09T07:00Z");
    expect(next("2026-03-09T07:01:00Z")).toBe("2026-03-10T07:00Z");
  });

  it("is right on the day when summer time ends, which has 25 hours", () => {
    expect(next("2026-11-01T06:59:00Z")).toBe("2026-11-01T07:00Z");
    expect(next("2026-11-01T07:01:00Z")).toBe("2026-11-02T08:00Z");
    expect(next("2026-11-01T08:30:00Z")).toBe("2026-11-02T08:00Z"); // half past one, for the first time
    expect(next("2026-11-01T09:30:00Z")).toBe("2026-11-02T08:00Z"); // and for the second time
    expect(next("2026-11-02T07:59:00Z")).toBe("2026-11-02T08:00Z");
    expect(next("2026-11-02T08:01:00Z")).toBe("2026-11-03T08:00Z");
  });

  it("goes over the end of a month and of a year", () => {
    expect(next("2026-02-28T20:00:00Z")).toBe("2026-03-01T08:00Z");
    expect(next("2026-12-31T20:00:00Z")).toBe("2027-01-01T08:00Z");
  });

  it("is ahead, at most 25 hours, and at midnight there in every hour of a year", () => {
    const clock = new Intl.DateTimeFormat("en-GB", { timeZone: "America/Los_Angeles", timeStyle: "medium" });
    const start = Date.parse("2026-01-01T00:30:15.250Z");
    const wrong = Array.from({ length: 365 * 24 }, (_, hour) => start + hour * HOUR).filter((now) => {
      const reset = nextReset(new Date(now)).getTime();
      return reset <= now || reset - now > 25 * HOUR || clock.format(reset) !== "00:00:00";
    });
    expect(wrong).toEqual([]);
  });
});

describe("the time left in words", () => {
  it("has hours and minutes, without those that are zero", () => {
    expect(inWords(12 * MINUTE)).toBe("in 12 min");
    expect(inWords(5 * HOUR + 12 * MINUTE)).toBe("in 5 h 12 min");
    expect(inWords(5 * HOUR)).toBe("in 5 h");
    expect(inWords(24 * HOUR + 30 * MINUTE)).toBe("in 24 h 30 min");
  });

  it("does not count seconds", () => {
    expect(inWords(2 * MINUTE - 1)).toBe("in 1 min");
    expect(inWords(MINUTE)).toBe("in 1 min");
    expect(inWords(MINUTE - 1)).toBe("in less than a minute");
    expect(inWords(0)).toBe("in less than a minute");
  });
});
