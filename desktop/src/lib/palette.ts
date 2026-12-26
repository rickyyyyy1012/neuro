/** What the command palette finds: pages by their name, and memories by their words. */
import { searchFacts, sortFacts } from "./format";
import type { Fact } from "./types";

export const MIN_LETTERS = 2; // one letter is in nearly every memory
export const MAX_MEMORIES = 6;

export interface Row {
  /** The same for as long as the row is there, whatever its place. */
  id: string;
  kind: "page" | "memory";
  /** The page that opens. */
  page: string;
  text: string;
}

const LETTER = /[\p{L}\p{N}]/u;

/** Whether a word in the text begins with this. Both are in lower case. */
function beginsWord(text: string, start: string): boolean {
  for (let at = text.indexOf(start); at >= 0; at = text.indexOf(start, at + 1)) {
    if (at === 0 || !LETTER.test(text[at - 1])) return true;
  }
  return false;
}

/** All of them without a query. Those that begin with it come first. */
export function findPages(pages: Readonly<Record<string, string>>, query: string): Row[] {
  const wanted = query.trim().toLowerCase();
  const place = (name: string) => name.toLowerCase().indexOf(wanted);
  return Object.entries(pages)
    .filter(([, name]) => place(name) >= 0)
    .sort(([, a], [, b]) => Number(place(a) > 0) - Number(place(b) > 0))
    .map(([page, name]) => ({ id: `page-${page}`, kind: "page", page, text: name }));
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
    .map(({ fact }) => ({ id: `memory-${fact.node_id}`, kind: "memory", page: "memory", text: fact.content.replace(/\s+/g, " ").trim() }));
}

/** The next row up or down. After the last one comes the first. */
export const step = (at: number, by: 1 | -1, rows: number) => (rows ? (at + by + rows) % rows : 0);
