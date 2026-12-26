/**
 * Movement that CSS cannot do: only once for a message, or from an old place to a new one. The chat page is hidden, not taken away,
 * while another page is open, and an animation in CSS would play again each time it comes back.
 *
 * Nothing waits for these, neither the focus nor what is removed. The styles cannot switch them off for somebody who wants less motion,
 * so it is asked for here.
 */
import { type RefObject, useEffect, useLayoutEffect, useRef, useState } from "react";

const OUT = "cubic-bezier(0.2, 0.8, 0.2, 1)"; // --out in base.css
const SPRING = "linear(0, 0.36 12%, 0.86 28%, 1.05 42%, 1.025 56%, 0.996 74%, 1)"; // --spring in base.css
const FRESH_MS = 2000;
const MAX_NEW = 3; // more than that is another list, not something that was added

const isCalm = () => matchMedia("(prefers-reduced-motion: reduce)").matches;

function play(element: Element, frames: Keyframe[], duration: number, more: KeyframeAnimationOptions = {}): Animation | null {
  return isCalm() ? null : element.animate(frames, { duration, easing: OUT, ...more });
}

// --------------------------------------------------------------- messages

const seen = new Set<string>();

/** Whether a message has only just come, and was not shown before. What is loaded from the history has not. */
export function isFresh(key: string, at: number | null, now: number, known: Set<string>): boolean {
  return at !== null && Math.abs(now - at) < FRESH_MS && !known.has(key);
}

/** Once in the life of a message, however often its element is made anew. The way is short, so that the end stays in view. */
export function arrive(element: Element, { key, at, role }: { key: string; at: number | null; role: "user" | "assistant" }): void {
  const fresh = isFresh(key, at, Date.now(), seen);
  seen.add(key);
  if (!fresh) return;
  if (role === "user") {
    // It leaves the message box: from below, and from its own corner.
    const from = { opacity: 0, transform: "translateY(12px) scale(0.96)", transformOrigin: "100% 100%" };
    play(element, [from, { opacity: 1, offset: 0.35 }, { opacity: 1, transform: "none", transformOrigin: "100% 100%" }], 420, { easing: SPRING });
    return;
  }
  // From the side, which does not make the content longer.
  play(element, [{ opacity: 0, transform: "translateX(-14px)" }, { opacity: 1, offset: 0.4 }, { opacity: 1, transform: "none" }], 520, { easing: SPRING });
  // The light behind it is in chat.css, and is not seen at any other time.
  play(element, [{ opacity: 0 }, { opacity: 1, offset: 0.2 }, { opacity: 0 }], 1600, { easing: "ease-out", pseudoElement: "::before" });
}

// ----------------------------------------------------------------- entrances

const ENTER_MS = 1000; // the last row has risen by then

/** A class for something that has just come: its rows rise once. Not again for a search, another order or a refresh. */
export function useEntering(there: boolean): string {
  const [entering, setEntering] = useState(true);
  useEffect(() => {
    if (!there) return;
    const timer = window.setTimeout(() => setEntering(false), ENTER_MS);
    return () => window.clearTimeout(timer);
  }, [there]);
  return entering ? "entering" : "";
}

// ------------------------------------------------------------------ her eyes

/**
 * She blinks now and then. Each time it is one short movement: an animation without an end would draw the window anew in every frame,
 * all day long. Returns what stops it.
 */
export function blinkNowAndThen(eyes: Iterable<Element>): () => void {
  const both = [...eyes];
  let timer = 0;
  const wait = () => {
    timer = window.setTimeout(() => {
      if (!document.hidden) for (const eye of both) play(eye, [{ transform: "none" }, { transform: "scaleY(0.08)" }, { transform: "none" }], 200);
      wait();
    }, 4000 + 5000 * Math.random());
  };
  wait();
  return () => window.clearTimeout(timer);
}

// ------------------------------------------------------------------- rows

export const fadeIn = (element: Element) => void play(element, [{ opacity: 0 }, { opacity: 1 }], 180);

/** Then calls `after`, at once if nothing may move. */
export function fadeOut(element: Element | null, after: () => void): void {
  const animation = element && play(element, [{ opacity: 1 }, { opacity: 0 }], 120);
  if (animation) animation.onfinish = after;
  else after();
}

export interface Change {
  id: string;
  /** How far away its old place is; null if it is new. */
  from: number | null;
}

/** What changed between two layouts of a list, by the top of each row. Nothing if it is another list, or was not seen before. */
export function changesIn(old: ReadonlyMap<string, number>, now: ReadonlyMap<string, number>): Change[] {
  const added = [...now.keys()].filter((id) => !old.has(id));
  if (!old.size || added.length > MAX_NEW) return [];
  return [...now].flatMap(([id, top]): Change[] => {
    const before = old.get(id);
    if (before === undefined) return [{ id, from: null }];
    return before === top ? [] : [{ id, from: before - top }];
  });
}

/** Rows (`data-id`) glide to their new place when `order` changes. Not if `quiet`: a search is another list, not a new order. */
export function useReorder(list: RefObject<HTMLElement | null>, order: string, quiet: boolean): void {
  const places = useRef<ReadonlyMap<string, number>>(new Map());
  const wasQuiet = useRef(quiet);
  useLayoutEffect(() => {
    const box = list.current;
    if (!box) return;
    const rows = new Map([...box.querySelectorAll<HTMLElement>(":scope > [data-id]")].map((row) => [row.dataset.id!, row]));
    const old = places.current;
    const isShown = box.offsetParent !== null; // on a hidden page nothing has a place
    places.current = new Map(isShown ? [...rows].map(([id, row]) => [id, row.offsetTop]) : []);
    const still = quiet || wasQuiet.current;
    wasQuiet.current = quiet;
    if (still) return;
    for (const { id, from } of changesIn(old, places.current)) {
      const row = rows.get(id)!;
      const top = row.offsetTop - box.offsetTop - box.scrollTop;
      if (top < -row.offsetHeight || top > box.clientHeight) continue; // out of view
      if (from === null) fadeIn(row);
      else play(row, [{ transform: `translateY(${from}px)` }, { transform: "none" }], 200);
    }
  }, [list, order, quiet]);
}
