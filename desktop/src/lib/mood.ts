/** Her mood as a colour: a little around the blue of the app, never far from it. Only for her mark and for the dots while she thinks. */
import type { Mood } from "./types";

const between = (value: unknown): number => (typeof value === "number" && Number.isFinite(value) ? Math.min(Math.max(value, 0), 1) : 0.5);

/** In the middle it is `--accent`. Mischief turns it from teal to a deeper blue, energy makes it brighter. */
export function moodColor({ energy, mischief }: Partial<Mood>): string {
  return `hsl(${Math.round(200 + 36 * (between(mischief) - 0.5))} 100% ${Math.round(75 + 8 * (between(energy) - 0.5))}%)`;
}
