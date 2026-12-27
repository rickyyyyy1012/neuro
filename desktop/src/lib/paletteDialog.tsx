/** The command palette (Ctrl+K): jump to pages, actions, chats, settings, and memories. */
import { type KeyboardEvent, useEffect, useId, useLayoutEffect, useMemo, useRef, useState } from "react";

import { Icon } from "./icons";
import { findActions, findChats, findMemories, findPages, findSettings, MIN_LETTERS, type Row, type RowKind, step } from "./palette";
import { useService } from "./service";
import { store } from "./settings";
import type { ChatInfo, Fact, SettingSection } from "./types";
import "../styles/palette.css";

const ORDER: readonly RowKind[] = ["page", "action", "chat", "setting", "memory"];
const GROUPS: Record<RowKind, string> = {
  page: "Pages",
  action: "Quick actions",
  chat: "Chats",
  setting: "Settings",
  memory: "Memories",
};
const FADE_OUT_MS = 140;

/** Drawn like those in icons.tsx. */
export function SearchIcon({ size = 16 }: { size?: number }) {
  return (
    <svg className="icon" viewBox="0 0 16 16" width={size} height={size} aria-hidden="true"
      fill="none" stroke="currentColor" strokeWidth={1.35} strokeLinecap="round">
      <circle cx="7" cy="7" r="4.5" /><path d="M10.4 10.4L14 14" />
    </svg>
  );
}

interface PaletteProps<Page extends string> {
  pages: Record<Page, string>;
  onOpen: (row: Row) => void;
  onClose: () => void;
}

export default function Palette<Page extends Parameters<typeof Icon>[0]["name"]>({ pages, onOpen, onClose }: PaletteProps<Page>) {
  const { api } = useService();
  const dialog = useRef<HTMLDialogElement>(null);
  const list = useRef<HTMLDivElement>(null);
  const closeTimer = useRef<number | null>(null);
  const closingRef = useRef(false);
  const listId = useId();
  const [query, setQuery] = useState("");
  const [at, setAt] = useState(0);
  const [closing, setClosing] = useState(false);
  const [facts, setFacts] = useState<Fact[] | null>(null);
  const [chats, setChats] = useState<ChatInfo[] | null>(null);
  const [sections, setSections] = useState<SettingSection[]>(() => store.get().settings?.sections ?? []);

  useEffect(() => {
    dialog.current?.showModal();
    return () => {
      if (closeTimer.current !== null) window.clearTimeout(closeTimer.current);
    };
  }, []);
  useEffect(() => {
    if (!api) return;
    let current = true;
    api.facts("all", false).then((all) => current && setFacts(all.facts), () => current && setFacts([]));
    api.chats().then((all) => current && setChats(all), () => current && setChats([]));
    if (!store.get().settings) {
      api.settings().then((loaded) => {
        if (!current) return;
        store.set(() => ({ settings: loaded }));
        setSections(loaded.sections);
      }, () => {});
    }
    return () => {
      current = false;
    };
  }, [api]);

  const rows = useMemo(
    () => [
      ...findPages(pages, query),
      ...findActions(query),
      ...findChats(chats ?? [], query),
      ...findSettings(sections, query),
      ...findMemories(facts ?? [], query),
    ],
    [pages, chats, sections, facts, query],
  );
  const chosen = Math.min(at, rows.length - 1); // -1: there is none
  const idOf = (row: Row) => `${listId}-${row.id}`;

  useLayoutEffect(() => {
    const row = list.current?.querySelector<HTMLElement>('[aria-selected="true"]');
    if (!row) return;
    list.current!.style.setProperty("--at", `${row.offsetTop}px`);
    if (chosen === 0) list.current!.scrollTop = 0; // with the title above it
    else row.scrollIntoView({ block: "nearest" });
  }, [chosen, rows]);

  const dismiss = (after?: () => void) => {
    if (closingRef.current) return;
    closingRef.current = true;
    setClosing(true);
    closeTimer.current = window.setTimeout(() => {
      closeTimer.current = null;
      dialog.current?.close();
      after?.();
      onClose();
    }, FADE_OUT_MS);
  };
  const open = (row: Row | undefined) => {
    if (!row) return;
    dismiss(() => onOpen(row));
  };
  const onKeyDown = (event: KeyboardEvent) => {
    if (event.nativeEvent.isComposing) return; // these keys belong to the input method
    if (event.key === "ArrowDown" || event.key === "ArrowUp") setAt(step(chosen, event.key === "ArrowDown" ? 1 : -1, rows.length));
    else if (event.key === "Enter") open(rows[chosen]);
    else return;
    event.preventDefault();
  };

  const letters = query.trim().length;
  const loading = api && (!facts || !chats);
  const nothing = letters < MIN_LETTERS ? "Type two letters to search chats, settings, and memories."
    : loading ? "Searching…" : `Nothing found for “${query.trim()}”.`;
  return (
    <dialog ref={dialog} className={closing ? "palette closing" : "palette"} aria-label="Search"
      onCancel={(event) => { event.preventDefault(); dismiss(); }}
      onMouseDown={(event) => { if (event.target === dialog.current) dismiss(); }}
      onClose={() => { if (!closingRef.current) onClose(); }}>
      <div className="ask">
        <SearchIcon size={18} />
        <input type="text" role="combobox" aria-label="Search pages, chats, settings, and memories" aria-autocomplete="list" aria-expanded={rows.length > 0}
          aria-controls={rows.length ? listId : undefined} aria-activedescendant={rows[chosen] && idOf(rows[chosen])}
          placeholder="Search pages, chats, settings, or memories…" autoComplete="off" spellCheck={false}
          value={query} onChange={(event) => { setQuery(event.target.value); setAt(0); }} onKeyDown={onKeyDown} />
        <kbd aria-hidden="true">Esc</kbd>
      </div>
      {rows.length > 0 ? (
        // The input keeps the focus, also when a row is pressed.
        <div ref={list} id={listId} className="found" role="listbox" aria-label="Search results" tabIndex={-1}
          onMouseDown={(event) => event.preventDefault()}>
          {ORDER.map((kind) => rows.some((row) => row.kind === kind) && (
            <div key={kind} role="group" aria-label={GROUPS[kind]}>
              <p className="title" aria-hidden="true">{GROUPS[kind]}</p>
              {rows.map((row, i) => row.kind === kind && (
                <div key={row.id} id={idOf(row)} className="row" role="option" aria-selected={i === chosen} title={kind === "memory" ? row.text : undefined}
                  onClick={() => open(row)}
                  // Only a pointer that really moves chooses: the list also scrolls away under a still one.
                  onPointerMove={({ movementX, movementY }) => (movementX || movementY) && setAt(i)}>
                  <Icon name={row.page as Page} />
                  <span className="text">{row.text}</span>
                  {row.hint && <span className="hint">{row.hint}</span>}
                  <kbd aria-hidden="true">Enter</kbd>
                </div>
              ))}
            </div>
          ))}
        </div>
      ) : <p className="nothing" role="status">{nothing}</p>}
    </dialog>
  );
}
