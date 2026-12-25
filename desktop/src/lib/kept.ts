/** What the chat page keeps for the next start of the app, in localStorage: what was typed must not be lost with it. */
import type { Kept, Label, Outgoing } from "./chat";

export type Drafts = Record<string, string>;

const NAME = "neuro.chat.";

/** "" if there is nothing, or if it cannot be read. */
function read(key: string): string {
  try {
    return localStorage.getItem(NAME + key) ?? "";
  } catch {
    return "";
  }
}

function parsed(key: string): unknown {
  try {
    return JSON.parse(read(key));
  } catch {
    return null;
  }
}

const isRecord = (value: unknown): value is Record<string, unknown> => typeof value === "object" && value !== null && !Array.isArray(value);
const only = <T>(record: unknown, fits: (value: unknown) => value is T): Record<string, T> =>
  Object.fromEntries(Object.entries(isRecord(record) ? record : {}).filter((entry): entry is [string, T] => fits(entry[1])));

const isText = (value: unknown): value is string => typeof value === "string";
const isLabel = (value: unknown) => isRecord(value) && isText(value.hash) && typeof value.at === "number";
const isLabels = (value: unknown): value is Label[] => Array.isArray(value) && value.every(isLabel);
const isOutgoing = (value: unknown): value is Outgoing =>
  isRecord(value) && isText(value.requestId) && isText(value.text) && isText(value.state) && typeof value.at === "number"
  && (value.chatId === null || isText(value.chatId));

/** Only what has the right form: something odd in there must not break the page at every start. */
export function readKept(): Kept & { drafts: Drafts } {
  const outgoing = parsed("outgoing");
  return {
    openId: read("open") || undefined,
    drafts: only(parsed("drafts"), isText),
    labels: only(parsed("labels"), isLabels),
    outgoing: Array.isArray(outgoing) ? outgoing.filter(isOutgoing) : [],
  };
}

export function keep(key: "open" | "drafts" | "labels" | "outgoing", value: string | object): void {
  try {
    localStorage.setItem(NAME + key, typeof value === "string" ? value : JSON.stringify(value));
  } catch {
    // then it is not there next time
  }
}
