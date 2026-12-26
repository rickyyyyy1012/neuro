/** The start screen: she sleeps until her service is there, opens her eyes, and makes way. Once per start of the app. */
import { type CSSProperties, useEffect, useRef, useState } from "react";

import { moodColor } from "./mood";
import { useService } from "./service";
import "../styles/splash.css";

const GRACE_MS = 250; // what is there by then needs no start screen
const LOOK_MS = 420; // from opening her eyes to leaving
const FADE_MS = 280; // as long as `--slow` in base.css
const LIMIT_MS = 15_000; // something is wrong then, and the app behind it can say what

/** What has happened, in ms since the start. null: not yet. */
export interface Seen {
  connectedAt: number | null;
  /** The user pressed something, or there is no service to wait for. */
  skippedAt: number | null;
}

interface Look {
  phase: "hidden" | "shown" | "leaving" | "gone";
  /** Whether her eyes are open. */
  awake: boolean;
  /** In how many ms to look again. null: never. */
  next: number | null;
}

/** What the start screen shows at `now`. */
export function splashAt(now: number, { connectedAt, skippedAt }: Seen): Look {
  const wakes = connectedAt ?? Infinity;
  const skips = skippedAt ?? Infinity;
  const awake = now >= wakes;
  if (Math.min(wakes, skips) < GRACE_MS) return { phase: "gone", awake, next: null }; // so it never shows
  if (now < GRACE_MS) return { phase: "hidden", awake, next: GRACE_MS - now };
  const leaves = Math.min(wakes + LOOK_MS, skips, LIMIT_MS);
  if (now < leaves) return { phase: "shown", awake, next: leaves - now };
  const gone = leaves + FADE_MS;
  return now < gone ? { phase: "leaving", awake, next: gone - now } : { phase: "gone", awake, next: null };
}

export function Splash() {
  const { info, connected, mood } = useService();
  const [start] = useState(() => performance.now());
  const seen = useRef<Seen>({ connectedAt: null, skippedAt: null });
  const [{ phase, awake }, setLook] = useState(() => splashAt(0, { connectedAt: null, skippedAt: null }));
  const down = info?.state === "down";
  const gone = phase === "gone";

  // By timers, not by the end of an animation: with reduced motion there is none.
  useEffect(() => {
    if (gone) return; // for good, also when the connection is lost later
    let timer = 0;
    const look = () => {
      window.clearTimeout(timer);
      const now = splashAt(performance.now() - start, seen.current);
      setLook(now);
      if (now.next !== null) timer = window.setTimeout(look, Math.ceil(now.next));
    };
    const skip = () => {
      seen.current.skippedAt ??= performance.now() - start;
      look();
    };
    if (connected) seen.current.connectedAt ??= performance.now() - start;
    if (down) skip();
    else look();
    // On the window and before the app, which may stop the event. It only listens: a key is still the app's.
    window.addEventListener("pointerdown", skip, true);
    window.addEventListener("keydown", skip, true);
    return () => {
      window.clearTimeout(timer);
      window.removeEventListener("pointerdown", skip, true);
      window.removeEventListener("keydown", skip, true);
    };
  }, [connected, down, gone, start]);

  if (phase === "hidden" || gone) return null;
  return (
    <div
      className={`splash${awake ? " awake" : ""}${phase === "leaving" ? " leaving" : ""}`}
      style={mood ? { "--mood": moodColor(mood) } as CSSProperties : undefined}
    >
      <div className="face" aria-hidden="true">
        <svg viewBox="0 0 32 32">
          <defs>
            <linearGradient id="splash-ring" x1="0" y1="0" x2="1" y2="1">
              {["#338CED", "#9887EF", "#E24D8B", "#E76624"].map((color, i) => <stop key={color} offset={i / 3} stopColor={color} />)}
            </linearGradient>
            <radialGradient id="splash-ball" cx="0.36" cy="0.28" r="0.7"><stop offset="0" stopColor="#34363f" /><stop offset="1" stopColor="#0c0c0f" /></radialGradient>
          </defs>
          <circle cx="16" cy="16" r="14" fill="url(#splash-ball)" />
          <circle className="ring" cx="16" cy="16" r="14" fill="none" stroke="url(#splash-ring)" strokeWidth="2.6" />
          <g className="eyes" fill="#fff"><ellipse cx="11.3" cy="16" rx="2.4" ry="4.8" /><ellipse cx="20.7" cy="16" rx="2.4" ry="4.8" /></g>
        </svg>
      </div>
      <p role="status">Neuro is waking up…</p>
    </div>
  );
}
