/** Room for the brain page. The page itself is a webview that Rust lays over this element. */
import { useEffect, useRef, useState } from "react";

import { type Bounds, hideBrain, native, showBrain } from "../lib/native";
import { useService } from "../lib/service";

type OnResult = (problem: string | null) => void;

let wanted: Bounds | null = null; // null: hidden
let onResult: OnResult = () => {};
let working = false;

/** One request at a time, then the latest wish: Rust may answer two of them in any order, and a resize makes many. */
async function setBrain(bounds: Bounds | null, then: OnResult): Promise<void> {
  wanted = bounds;
  onResult = then;
  if (working) return;
  working = true;
  let done: Bounds | null | undefined;
  while (done !== wanted) {
    done = wanted;
    await (done ? showBrain(done) : hideBrain()).then(
      () => onResult(null),
      (problem) => onResult(String(problem)),
    );
  }
  working = false;
}

export default function BrainPage() {
  const { api } = useService(); // another one after a restart of the service, whose token is new
  const [problem, setProblem] = useState<string | null>(null);
  const room = useRef<HTMLDivElement>(null);

  useEffect(() => {
    const element = room.current;
    if (!element || !api) return;
    const place = () => {
      const { x, y, width, height } = element.getBoundingClientRect();
      void setBrain(document.hidden ? null : { x, y, width, height }, setProblem); // or it goes on drawing in a minimised window
    };
    const watcher = new ResizeObserver(place); // it also calls once at the start
    watcher.observe(element);
    document.addEventListener("visibilitychange", place);
    return () => {
      watcher.disconnect();
      document.removeEventListener("visibilitychange", place);
      void setBrain(null, () => {});
    };
  }, [api]);

  const text = !api
    ? "The brain page needs Neuro's service, which is not running."
    : native ? problem : "The brain page is only shown in the app.";
  return <div ref={room} style={{ height: "100%" }}>{text && <p className="empty">{text}</p>}</div>;
}
