import { useEffect, useState, useSyncExternalStore } from "react";

import { onNavigate } from "./lib/native";
import { useService } from "./lib/service";
import { store } from "./lib/settings";
import BrainPage from "./pages/BrainPage";
import ChatPage from "./pages/ChatPage";
import MemoryPage from "./pages/MemoryPage";
import SettingsPage from "./pages/SettingsPage";
import StatusPage from "./pages/StatusPage";

const PAGES = { chat: "Chat", brain: "Brain", memory: "Memory", settings: "Settings", status: "Status" } as const;
type Page = keyof typeof PAGES;

function ServiceLine() {
  const { info, connected } = useService();
  const [text, dot] = connected
    ? ["Connected", "var(--good)"]
    : info?.state === "down"
      ? ["Service is not running", "var(--bad)"]
      : ["Connecting…", "var(--quiet)"];
  return <div className="link" style={{ "--dot": dot } as React.CSSProperties} title={info?.problem ?? undefined}>{text}</div>;
}

const hasDraft = () => Object.keys(store.get().draft).length > 0;

export default function App() {
  const [page, setPage] = useState<Page>("chat");
  const unsaved = useSyncExternalStore(store.subscribe, hasDraft);
  useEffect(() => onNavigate((to) => to in PAGES && setPage(to as Page)), []);

  return (
    <div className="shell">
      <aside className="side">
        <div className="brand">Neuro</div>
        <nav aria-label="Pages">
          {(Object.keys(PAGES) as Page[]).map((name) => (
            <button key={name} aria-current={page === name ? "page" : undefined} onClick={() => setPage(name)}>
              {PAGES[name]}
              {name === "settings" && unsaved && <span className="dot"><span className="visually-hidden">, unsaved changes</span></span>}
            </button>
          ))}
        </nav>
        <ServiceLine />
      </aside>
      <main>
        {/* The chat stays: it keeps the draft, and goes on receiving. */}
        <div hidden={page !== "chat"}><ChatPage active={page === "chat"} /></div>
        {page === "brain" && <div><BrainPage /></div>}
        {page === "memory" && <div><MemoryPage /></div>}
        {page === "settings" && <div><SettingsPage /></div>}
        {page === "status" && <div><StatusPage /></div>}
      </main>
    </div>
  );
}
