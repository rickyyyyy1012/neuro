/** Room for the brain page. The page itself is a webview that Rust lays over this element. */
import { useEffect, useRef } from "react";

import { hideBrain, native, showBrain } from "../lib/native";
import { useService } from "../lib/service";
import { useToast } from "../lib/toast";

export default function BrainPage() {
  const { api } = useService(); // another one after a restart of the service, whose token is new
  const toast = useToast();
  const room = useRef<HTMLDivElement>(null);

  useEffect(() => {
    const element = room.current;
    if (!element || !api) return;
    const place = () => {
      const { x, y, width, height } = element.getBoundingClientRect();
      showBrain({ x, y, width, height }).catch((problem) => toast(String(problem), { bad: true }));
    };
    const watcher = new ResizeObserver(place); // it also calls once at the start
    watcher.observe(element);
    return () => {
      watcher.disconnect();
      void hideBrain().catch(() => {});
    };
  }, [api, toast]);

  return (
    <div ref={room} style={{ height: "100%" }}>
      {!api && <p className="empty">The brain page needs Neuro's service, which is not running.</p>}
      {api && !native && <p className="empty">The brain page is only shown in the app.</p>}
    </div>
  );
}
