/** When Gemini counts from zero again. Its day starts at midnight in Los Angeles, wherever the user is. */
const SECOND = 1000;
const MINUTE = 60 * SECOND;

const there = new Intl.DateTimeFormat("en-US", {
  timeZone: "America/Los_Angeles", hourCycle: "h23",
  year: "numeric", month: "numeric", day: "numeric", hour: "numeric", minute: "numeric", second: "numeric",
});

/** What to add to a time so that its UTC fields are those of a clock there, in milliseconds. */
function offset(time: number): number {
  const at = Object.fromEntries(there.formatToParts(time).map(({ type, value }) => [type, Number(value)]));
  // The parts have no milliseconds, so the time is taken without them too.
  return Date.UTC(at.year, at.month - 1, at.day, at.hour, at.minute, at.second) - Math.floor(time / SECOND) * SECOND;
}

/** The next midnight there. At midnight itself it is the one after, because the count has just started. */
export function nextReset(now: Date): Date {
  const before = offset(now.getTime());
  const today = new Date(now.getTime() + before);
  const midnight = Date.UTC(today.getUTCFullYear(), today.getUTCMonth(), today.getUTCDate() + 1);
  // The clocks may change before that midnight, so the offset is read again close to it.
  return new Date(midnight - offset(midnight - before));
}

/** "in 5 h 12 min". No days, because the day on which summer time ends has 25 hours. */
export function inWords(ms: number): string {
  const minutes = Math.floor(ms / MINUTE);
  if (minutes < 1) return "in less than a minute";
  const parts = [[Math.floor(minutes / 60), "h"], [minutes % 60, "min"]] as const;
  return `in ${parts.filter(([value]) => value).map(([value, unit]) => `${value} ${unit}`).join(" ")}`;
}
