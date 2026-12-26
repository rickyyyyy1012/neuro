import { useEffect, useState, useSyncExternalStore } from "react";

import { Boundary } from "./lib/boundary";
import { Icon } from "./lib/icons";
import { moodColor } from "./lib/mood";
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
const NAMES = Object.keys(PAGES) as Page[];

function ServiceLine() {
  const { info, connected } = useService();
  const [text, state] = connected
    ? ["Connected", "up"]
    : info?.state === "down"
      ? ["Service is not running", "down"]
      : ["Connecting…", "connecting"];
  return <div className="link" data-state={state} title={info?.problem ?? text}><span className="name">{text}</span></div>;
}

/** Her mark: a ring that is not quite closed, with something in it. */
function Brand() {
  return (
    <div className="brand">
      <svg viewBox="0 0 20 20" width="20" height="20" aria-hidden="true" fill="none" stroke="currentColor" strokeWidth="2" strokeLinecap="round">
        <path d="M14.6 4.2A7.5 7.5 0 1 0 17.5 10" />
        <circle cx="10" cy="10" r="2" fill="currentColor" stroke="none" />
      </svg>
      <span className="name">Neuro</span>
    </div>
  );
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
      <h2>This Neuro is from before the app</h2>
      <p>Neuro is running, but it was started before this app was installed.</p>
      <p>Quit it where it was started (its tray icon, or the neuro.cmd window). Then start it again, there or by opening this app anew.</p>
    </div>
  );
}

export default function App() {
  const [page, setPage] = useState<Page>("chat");
  const { info, outdated, mood } = useService();
  const unsaved = useSyncExternalStore(store.subscribe, hasDraft);
  useEffect(() => {
    window.addEventListener("contextmenu", onContextMenu);
    return () => window.removeEventListener("contextmenu", onContextMenu);
  }, []);
  useEffect(() => onNavigate((to) => to in PAGES && setPage(to as Page)), []);

  return (
    <div className="shell" style={mood ? { "--mood": moodColor(mood) } as React.CSSProperties : undefined}>
      <aside className="side">
        <Brand />
        <nav aria-label="Pages" style={{ "--at": NAMES.indexOf(page) } as React.CSSProperties}>
          {NAMES.map((name) => (
            <button key={name} aria-current={page === name ? "page" : undefined} title={PAGES[name]} onClick={() => setPage(name)}>
              <Icon name={name} />
              <span className="name">{PAGES[name]}</span>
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
            {page === "brain" && <div className="still"><Boundary><BrainPage /></Boundary></div>}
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
