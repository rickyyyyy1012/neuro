import { useEffect, useState } from "react";

const DURATION_MS = 900;
const still = () => window.matchMedia("(prefers-reduced-motion: reduce)").matches;

/** Counts from zero to `value` once, when it is first shown. Later values are there at once. */
export function useCountUp(value: number): number {
  const [part, setPart] = useState(() => (still() ? 1 : 0));

  useEffect(() => {
    if (still()) return;
    let start: number | null = null;
    let frame = 0;
    const step = (now: number) => {
      start ??= now;
      const time = Math.min((now - start) / DURATION_MS, 1);
      setPart(1 - (1 - time) ** 3); // fast at first, exactly 1 at the end
      if (time < 1) frame = requestAnimationFrame(step);
    };
    frame = requestAnimationFrame(step);
    return () => cancelAnimationFrame(frame);
  }, []);

  if (part === 1) return value;
  return Number.isInteger(value) ? Math.round(value * part) : value * part;
}
