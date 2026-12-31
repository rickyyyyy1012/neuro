import { useCallback, useEffect, useRef, useState, useSyncExternalStore } from "react";

import { Boundary } from "./lib/boundary";
import { Icon } from "./lib/icons";
import { moodColor } from "./lib/mood";
import { blinkNowAndThen } from "./lib/motion";
import { onNavigate } from "./lib/native";
import { type Jump, placeOf, type Row } from "./lib/palette";
import Palette, { SearchIcon } from "./lib/paletteDialog";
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

/** Her face, as on the icon (`scripts/make_icon.py`): a black ball with two eyes, in a ring of the brain page's colours. */
function Brand() {
  const face = useRef<HTMLDivElement>(null);
  useEffect(() => blinkNowAndThen(face.current!.querySelectorAll("ellipse")), []);
  return (
    <div className="brand" ref={face}>
      <svg viewBox="0 0 32 32" width="28" height="28" aria-hidden="true">
        <defs>
          <linearGradient id="ring" x1="0" y1="0" x2="1" y2="1">
            {["#338CED", "#9887EF", "#E24D8B", "#E76624"].map((color, i) => <stop key={color} offset={i / 3} stopColor={color} />)}
          </linearGradient>
          <radialGradient id="ball" cx="0.36" cy="0.28" r="0.7"><stop offset="0" stopColor="#34363f" /><stop offset="1" stopColor="#0c0c0f" /></radialGradient>
        </defs>
        <circle cx="16" cy="16" r="14" fill="url(#ball)" />
        <circle className="ring" cx="16" cy="16" r="14" fill="none" stroke="url(#ring)" strokeWidth="2.6" />
        <g className="eyes" fill="#fff"><ellipse cx="11.3" cy="16" rx="2.4" ry="4.8" /><ellipse cx="20.7" cy="16" rx="2.4" ry="4.8" /></g>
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

/** Where the pointer is on a card, for the light that follows it (`.card` in base.css). */
function onPointerMove(event: PointerEvent) {
  const card = event.target instanceof Element ? event.target.closest<HTMLElement>(".card") : null;
  if (!card) return;
  const { left, top } = card.getBoundingClientRect();
  card.style.setProperty("--x", `${Math.round(event.clientX - left)}px`);
  card.style.setProperty("--y", `${Math.round(event.clientY - top)}px`);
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
  const [{ page, jump }, setPlace] = useState<{ page: Page; jump: Jump | null }>({ page: "chat", jump: null });
  const setPage = (next: Page) => setPlace({ page: next, jump: null }); // a jump is over then, or it would come again with each visit
  const openBrain = useCallback(() => setPlace({ page: "brain", jump: null }), []);
  const [paletteOpen, setPaletteOpen] = useState(false);
  const jumpSeq = useRef(0);
  const openFromPalette = (row: Row) => setPlace(placeOf(row, ++jumpSeq.current) as { page: Page; jump: Jump | null });
  const { info, outdated, mood } = useService();
  const unsaved = useSyncExternalStore(store.subscribe, hasDraft);
  useEffect(() => {
    window.addEventListener("contextmenu", onContextMenu);
    window.addEventListener("pointermove", onPointerMove, { passive: true });
    return () => {
      window.removeEventListener("contextmenu", onContextMenu);
      window.removeEventListener("pointermove", onPointerMove);
    };
  }, []);
  useEffect(() => onNavigate((to) => to in PAGES && setPage(to as Page)), []);
  useEffect(() => {
    const onKey = (event: KeyboardEvent) => {
      if (!event.ctrlKey || event.shiftKey || event.altKey || event.key.toLowerCase() !== "k") return;
      event.preventDefault();
      if (!document.querySelector("dialog[open]")) setPaletteOpen(true); // a question that is open comes first
    };
    window.addEventListener("keydown", onKey);
    return () => window.removeEventListener("keydown", onKey);
  }, []);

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
        <button className="find" title="Search (Ctrl+K)" aria-haspopup="dialog" aria-keyshortcuts="Control+K" onClick={() => setPaletteOpen(true)}>
          <SearchIcon />
          <span className="name">Search</span>
          <kbd aria-hidden="true">Ctrl K</kbd>
        </button>
        <ServiceLine />
      </aside>
      <main>
        {outdated ? <div><Outdated /></div> : (
          <>
            {/* The chat stays: it keeps the draft, and goes on receiving. */}
            <div hidden={page !== "chat"}><Boundary><ChatPage active={page === "chat"} jump={page === "chat" ? jump : null} onBrain={openBrain} /></Boundary></div>
            {/* The brain page is a window that lies over ours, so it would hide the palette. */}
            {page === "brain" && !paletteOpen && <div className="still"><Boundary><BrainPage /></Boundary></div>}
            {page === "memory" && <div><Boundary><MemoryPage jump={jump} /></Boundary></div>}
            {page === "backups" && <div><Boundary><BackupsPage /></Boundary></div>}
            {page === "settings" && <div><Boundary><SettingsPage jump={jump} /></Boundary></div>}
            {page === "status" && <div><Boundary><StatusPage /></Boundary></div>}
          </>
        )}
      </main>
      {paletteOpen && <Palette<Page> pages={PAGES} onOpen={openFromPalette} onClose={() => setPaletteOpen(false)} />}
    </div>
  );
}
