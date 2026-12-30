/** What the command palette finds: pages, quick actions, chats, settings, and memories. */
import { searchFacts, sortFacts } from "./format";
import { idOf, search as searchSettings } from "./settings";
import type { ChatInfo, Fact, SettingSection } from "./types";

export const MIN_LETTERS = 2; // one letter is in nearly every memory
export const MAX_MEMORIES = 8;
export const MAX_CHATS = 5;
export const MAX_SETTINGS = 6;

export type RowKind = "page" | "action" | "chat" | "setting" | "memory";

export interface Row {
  /** The same for as long as the row is there, whatever its place. */
  id: string;
  kind: RowKind;
  /** The page that opens. */
  page: string;
  text: string;
  /** Optional short metadata shown on the right. */
  hint?: string;
  /** Optional sub-target inside the page (chat id, setting id, memory, or sub-view). */
  target?: string;
}

/** What a page is to show, for as long as it stays open. */
export interface Jump {
  target: string;
  /** Another one for each choice, so that the same target can be chosen twice. */
  seq: number;
}

/** The page to open, and where on it: nowhere for a row that names only a page. */
export const placeOf = ({ page, target }: Pick<Row, "page" | "target">, seq: number): { page: string; jump: Jump | null } =>
  ({ page, jump: target ? { target, seq } : null });

const MEMORY = "memory-";

/** The memory that a target names, or null if it is one of the page's lists. */
export const memoryOf = (target: string): string | null => (target.startsWith(MEMORY) ? target.slice(MEMORY.length) : null);

const LETTER = /[\p{L}\p{N}]/u;

/** Whether a word in the text begins with this. Both are in lower case. */
function beginsWord(text: string, start: string): boolean {
  for (let at = text.indexOf(start); at >= 0; at = text.indexOf(start, at + 1)) {
    if (at === 0 || !LETTER.test(text[at - 1])) return true;
  }
  return false;
}

const ACTIONS: readonly Row[] = [
  { id: "action-new-chat", kind: "action", page: "chat", text: "New chat", hint: "Chat", target: "new" },
  { id: "action-forgotten", kind: "action", page: "memory", text: "Forgotten memories", hint: "Memory", target: "forgotten" },
  { id: "action-talks", kind: "action", page: "memory", text: "Conversation notes", hint: "Memory", target: "talks" },
];

/** All of them without a query. Those that begin with it come first. */
export function findPages(pages: Readonly<Record<string, string>>, query: string): Row[] {
  const wanted = query.trim().toLowerCase();
  const place = (name: string) => name.toLowerCase().indexOf(wanted);
  return Object.entries(pages)
    .filter(([, name]) => place(name) >= 0)
    .sort(([, a], [, b]) => Number(place(a) > 0) - Number(place(b) > 0))
    .map(([page, name]) => ({ id: `page-${page}`, kind: "page", page, text: name }));
}

/** Quick actions that jump to common states. */
export function findActions(query: string): Row[] {
  const wanted = query.trim().replace(/\s+/g, " ").toLowerCase();
  if (!wanted) return [...ACTIONS];
  const words = wanted.split(" ");
  return ACTIONS.filter(({ text, hint = "" }) => {
    const hay = `${text} ${hint}`.toLowerCase();
    return words.every((word) => hay.includes(word));
  });
}

/** Past chats matched by title, word-start matches first. */
export function findChats(chats: ChatInfo[], query: string): Row[] {
  const wanted = query.trim().replace(/\s+/g, " ").toLowerCase();
  if (wanted.length < MIN_LETTERS) return [];
  const words = wanted.split(" ");
  const rank = (title: string) => {
    const text = title.replace(/\s+/g, " ").toLowerCase();
    if (beginsWord(text, wanted)) return 0;
    return words.every((word) => beginsWord(text, word)) ? 1 : 2;
  };
  return chats
    .filter(({ title }) => {
      const text = title.toLowerCase();
      return words.every((word) => text.includes(word));
    })
    .map((chat) => ({ chat, rank: rank(chat.title) }))
    .sort((a, b) => a.rank - b.rank || (b.chat.updated_at ?? "").localeCompare(a.chat.updated_at ?? ""))
    .slice(0, MAX_CHATS)
    .map(({ chat }) => ({
      id: `chat-${chat.chat_id}`,
      kind: "chat",
      page: "chat",
      text: chat.title.replace(/\s+/g, " ").trim(),
      hint: `${chat.message_count} ${chat.message_count === 1 ? "msg" : "msgs"}`,
      target: chat.chat_id,
    }));
}

/** Matching settings across all sections, jumping straight to the control. */
export function findSettings(sections: SettingSection[], query: string): Row[] {
  const wanted = query.trim().replace(/\s+/g, " ").toLowerCase();
  if (wanted.length < MIN_LETTERS) return [];
  const found: Row[] = [];
  for (const section of searchSettings(sections, wanted)) {
    for (const field of section.fields) {
      found.push({
        id: `setting-${idOf(section.name, field.key)}`,
        kind: "setting",
        page: "settings",
        text: field.label,
        hint: section.title,
        target: idOf(section.name, field.key),
      });
      if (found.length >= MAX_SETTINGS) return found;
    }
  }
  return found;
}

/** The best few: first with the query as it was typed, then with its words, then the rest ("cat" is in "education" too). */
export function findMemories(facts: Fact[], query: string): Row[] {
  const wanted = query.trim().replace(/\s+/g, " ").toLowerCase();
  if (wanted.length < MIN_LETTERS) return [];
  const rank = ({ content }: Fact) => {
    const text = content.replace(/\s+/g, " ").toLowerCase();
    if (beginsWord(text, wanted)) return 0;
    return wanted.split(" ").every((word) => beginsWord(text, word)) ? 1 : 2;
  };
  return sortFacts(searchFacts(facts, wanted), "importance")
    .map((fact) => ({ fact, rank: rank(fact) }))
    .sort((a, b) => a.rank - b.rank) // equal ones stay in the order of their importance
    .slice(0, MAX_MEMORIES)
    .map(({ fact }) => ({
      id: MEMORY + fact.node_id,
      kind: "memory",
      page: "memory",
      text: fact.content.replace(/\s+/g, " ").trim(),
      hint: fact.category ?? fact.topics[0] ?? undefined,
      target: MEMORY + fact.node_id,
    }));
}

/** The next row up or down. After the last one comes the first. */
export const step = (at: number, by: 1 | -1, rows: number) => (rows ? (at + by + rows) % rows : 0);
