import { useEffect, useState, useSyncExternalStore } from "react";

import { Boundary } from "./lib/boundary";
import { onNavigate } from "./lib/native";
import { useService } from "./lib/service";
import { changesOf, store } from "./lib/settings";
import BackupsPage from "./pages/BackupsPage";
import BrainPage from "./pages/BrainPage";
import ChatPage from "./pages/ChatPage";
import MemoryPage from "./pages/MemoryPage";
import SettingsPage from "./pages/SettingsPage";
import StatusPage from "./pages/StatusPage";

const PAGES = { chat: "Chat", brain: "Brain", memory: "Memory", backups: "Backups", settings: "Settings", status: "Status" } as const;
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

/** The menu of the browser can reload the page, and what was typed would be gone. It stays where it is needed, for copy and paste. */
function onContextMenu(event: MouseEvent) {
  const inText = event.target instanceof Element && event.target.closest("input, textarea");
  if (!inText && getSelection()?.isCollapsed !== false) event.preventDefault();
}

const hasDraft = () => {
  const { settings, draft } = store.get();
  return settings !== null && changesOf(settings, draft).length > 0;
};

function Outdated() {
  return (
    <div className="empty" role="alert">
      <p>Neuro is running, but it was started before this app was installed.</p>
      <p>Quit it where it was started (its tray icon, or the neuro.cmd window). Then start it again, there or by opening this app anew.</p>
    </div>
  );
}

export default function App() {
  const [page, setPage] = useState<Page>("chat");
  const { info, outdated } = useService();
  const unsaved = useSyncExternalStore(store.subscribe, hasDraft);
  useEffect(() => {
    window.addEventListener("contextmenu", onContextMenu);
    return () => window.removeEventListener("contextmenu", onContextMenu);
  }, []);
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
              {name === "status" && info?.problem && <span className="dot bad" title={info.problem}><span className="visually-hidden">, something is wrong</span></span>}
            </button>
          ))}
        </nav>
        <ServiceLine />
      </aside>
      <main>
        {outdated ? <div><Outdated /></div> : (
          <>
            {/* The chat stays: it keeps the draft, and goes on receiving. */}
            <div hidden={page !== "chat"}><Boundary><ChatPage active={page === "chat"} /></Boundary></div>
            {page === "brain" && <div><Boundary><BrainPage /></Boundary></div>}
            {page === "memory" && <div><Boundary><MemoryPage /></Boundary></div>}
            {page === "backups" && <div><Boundary><BackupsPage /></Boundary></div>}
            {page === "settings" && <div><Boundary><SettingsPage /></Boundary></div>}
            {page === "status" && <div><Boundary><StatusPage /></Boundary></div>}
          </>
        )}
      </main>
    </div>
  );
}
