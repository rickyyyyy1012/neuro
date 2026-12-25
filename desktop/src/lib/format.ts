/** Texts, numbers and orders for the memory and the status page. */
import type { Fact, Status, Talk } from "./types";

const LOCALE = "en-GB"; // English, with a 24-hour clock
const SECOND = 1000;
const MINUTE = 60 * SECOND;
const HOUR = 60 * MINUTE;
const DAY = 24 * HOUR;

const numbers = new Intl.NumberFormat(LOCALE, { maximumFractionDigits: 1 });
const percents = new Intl.NumberFormat(LOCALE, { style: "percent" });
const moments = new Intl.DateTimeFormat(LOCALE, { dateStyle: "medium", timeStyle: "short" });
const days = new Intl.DateTimeFormat(LOCALE, { dateStyle: "medium" });
const times = new Intl.DateTimeFormat(LOCALE, { timeStyle: "short" });
const clocks = new Intl.DateTimeFormat(LOCALE, { timeStyle: "medium" });
const relatives = new Intl.RelativeTimeFormat(LOCALE);
const plurals = new Intl.PluralRules(LOCALE);

export const number = (value: number) => numbers.format(value);
export const percent = (share: number) => percents.format(share);
/** `count(1, "chat")` is "1 chat". */
export const count = (value: number, one: string, many = `${one}s`) =>
  `${number(value)} ${plurals.select(value) === "one" ? one : many}`;

// ------------------------------------------------------------------- time

/** Milliseconds, or null. Like the service, takes a time without a zone as UTC. */
export function parseTime(raw: string | null | undefined): number | null {
  if (!raw) return null;
  const time = Date.parse(/(Z|[+-]\d\d:?\d\d)$/i.test(raw) ? raw : `${raw}Z`);
  return Number.isNaN(time) ? null : time;
}

export const dateTime = (time: number) => moments.format(time);
export const day = (time: number) => days.format(time);
export const timeOfDay = (time: number) => times.format(time);
export const clock = (time: number) => clocks.format(time);

/** "just now", "3 hours ago", "1 day ago". The clocks of two processes may differ a little: the future is "just now". */
export function ago(time: number, now: number): string {
  const passed = now - time;
  if (passed < MINUTE) return "just now";
  if (passed < HOUR) return relatives.format(-Math.floor(passed / MINUTE), "minute");
  if (passed < DAY) return relatives.format(-Math.floor(passed / HOUR), "hour");
  const days = Math.floor(passed / DAY);
  if (days < 7) return relatives.format(-days, "day");
  if (days < 31) return relatives.format(-Math.floor(days / 7), "week");
  if (days < 365) return relatives.format(-Math.floor(days / 30.4), "month");
  return relatives.format(-Math.floor(days / 365), "year");
}

/** How long something has been running: its two largest units. */
export function duration(ms: number): string {
  if (ms < MINUTE) return "less than a minute";
  const [days, hours, minutes] = [Math.floor(ms / DAY), Math.floor(ms / HOUR) % 24, Math.floor(ms / MINUTE) % 60];
  const parts = days ? [`${number(days)} d`, hours && `${hours} h`] : [hours && `${hours} h`, minutes && `${minutes} min`];
  return parts.filter(Boolean).join(" ");
}

// ------------------------------------------------------------------ meters

/** The filled part of a bar, 0 to 1. */
export const share = (value: number, limit: number) => (limit > 0 ? Math.min(1, Math.max(0, value / limit)) : 0);

/** What a bar says besides its length, so that its colour is not the only sign. */
export function quotaNote(used: number, limit: number): "" | "nearly used up" | "used up" {
  if (limit <= 0) return "";
  return used >= limit ? "used up" : used >= limit * 0.8 ? "nearly used up" : "";
}

/** Today's requests by model, most first. The one that answers now is there even if it had none yet. */
export function modelRows({ requests, model }: Pick<Status, "requests" | "model">) {
  return Object.entries({ [model]: 0, ...requests })
    .map(([name, used]) => ({ name, used, now: name === model }))
    .sort((a, b) => b.used - a.used || a.name.localeCompare(b.name));
}

// ------------------------------------------------------------------- facts

export type FactSort = "newest" | "importance" | "recalled";

/** Category and topics, each once. "pinned" is a topic only for the service. */
export function factLabels({ category, topics }: Pick<Fact, "category" | "topics">): string[] {
  return [...new Set([category, ...topics].filter((label): label is string => !!label && label !== "pinned"))];
}

function withEveryWord<T>(items: T[], query: string, texts: (item: T) => string[]): T[] {
  const words = query.toLowerCase().split(/\s+/).filter(Boolean);
  if (!words.length) return items;
  return items.filter((item) => {
    const text = texts(item).join("\n").toLowerCase();
    return words.every((word) => text.includes(word));
  });
}

/** Those that contain every word of the query, in the text or in a label. */
export const searchFacts = (facts: Fact[], query: string) =>
  withEveryWord(facts, query, (fact) => [fact.content, ...factLabels(fact)]);
export const searchTalks = (talks: Talk[], query: string) => withEveryWord(talks, query, ({ points }) => points);

/** The list as it was read again, with those that were forgotten a moment ago still in their places, so that it can be undone. */
export function withForgotten(next: Talk[], old: Talk[], gone: ReadonlySet<string>): Talk[] {
  const there = new Set(next.map(({ id }) => id));
  const start = (talk: Talk) => parseTime(talk.start) ?? 0;
  return [...next, ...old.filter(({ id }) => gone.has(id) && !there.has(id))].sort((a, b) => start(b) - start(a));
}

/** `importance`: what to sort a fact by instead of its own, so that it stays in its place after a change. */
export function sortFacts(facts: Fact[], sort: FactSort, importance?: ReadonlyMap<string, number>): Fact[] {
  const newest = (fact: Fact) => parseTime(fact.created_at) ?? 0;
  const key = {
    newest,
    importance: (fact: Fact) => importance?.get(fact.node_id) ?? fact.importance,
    recalled: (fact: Fact) => parseTime(fact.last_retrieved) ?? 0,
  }[sort];
  return facts
    .map((fact) => ({ fact, key: key(fact), newest: newest(fact) }))
    .sort((a, b) => b.key - a.key || b.newest - a.newest || a.fact.node_id.localeCompare(b.fact.node_id))
    .map(({ fact }) => fact);
}

/** For a label: one line, not too long. */
export function shorten(text: string, limit = 60): string {
  const line = text.replace(/\s+/g, " ").trim();
  return line.length <= limit ? line : `${line.slice(0, limit - 1).trimEnd()}…`;
}

// --------------------------------------------------------------------- log

/** How many lines at the start of `before` are gone in `after`, which is the same log a little later. */
export function droppedLines(before: string[], after: string[]): number {
  for (let gone = 0; gone < before.length; gone++) {
    if (before.slice(gone).every((line, i) => line === after[i])) return gone;
  }
  return before.length;
}
