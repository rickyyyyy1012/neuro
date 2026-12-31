/**
 * The state of the chat page, and what changes it. Pure: nothing here talks to the service or reads the clock.
 *
 * What the page shows is, in this order: what the service has stored (`history`), what came in since that was loaded
 * (`live`), and what this app sent and has no answer to (`outgoing`). A turn is stored only with its answer, so a message
 * that waits is never in the history. One that failed can get there: Neuro reads it again with the next message of its chat,
 * and stores it with that. So after each answer the history is asked for those too.
 */
import { parseTime } from "./format";
import type { ChatInfo, ErrorEvent, HistoryMessage, InputSource, Memories, ReplyEvent, ServiceEvent, Status, UserMessageEvent } from "./types";

/** A turn is stored a moment before its event arrives. Both clocks are this PC's. */
const STORED_BEFORE_MS = 10_000;
/** A message is stored with its answer, which can take minutes if Gemini fails a few times. */
const STORED_AFTER_MS = 15 * 60_000;
/** A turn of the service ends after two minutes. One more is for the turn that it may have waited for. */
const STILL_COMING_MS = 3 * 60_000;
const MAX_LABELS = 300; // of one chat
const QUOTE_CHARS = 60;
const EMPTY_TITLE = "New chat"; // the service's title for a chat without a message
const STORED = "stored-"; // begins the key of a message that was first seen in the history
const IMAGE_ONLY = "[image]"; // what it stores for a message that is only an image

/** With these the brain never got the message, or has thrown it away. After any other error it reads it with the next one. */
const NOT_KEPT = new Set(["busy", "timeout", "GeminiBlockedError", "PromptBudgetExceeded"]);

const NOT_ANSWERED = "The connection was lost before an answer came.";
const NOT_SENT = "This was not sent: the app was closed before its chat was made.";
const PROBLEMS: Partial<Record<string, string>> = {
  busy: "Neuro still has other messages to answer. Try again in a moment.",
  timeout: "Neuro took too long to answer, so she stopped. Gemini may be slow right now. Try again.",
  GeminiRateLimitError: "Gemini's limit is reached. Try again in a bit.",
  GeminiBlockedError: "Gemini's filters stopped this one. Try putting it another way.",
  PromptBudgetExceeded: "That is too much text at once. Try a shorter message.",
  MissingAPIKeyError: "There is no Gemini key yet. Add one in Settings.",
};
const VIA: Record<InputSource, string | undefined> = {
  terminal: undefined, // also what is typed here
  proactive: undefined,
  screenshot: "Screenshot",
  watch: "Watch",
  brief: "Daily brief",
  discord: "Discord",
  "discord-reaction": "Discord",
  "discord-voice": "Discord voice",
};

export interface Entry {
  /** Stays the same from the moment a message is sent, or came in, through every reload. */
  key: string;
  role: "user" | "assistant";
  text: string;
  at: number | null;
  /** The roleplay character who said it. */
  as?: string;
  /** Where it came from, if not from a keyboard at this PC. The history does not know. */
  via?: string;
  speaker?: string;
  /** The message that it answers. */
  quote?: { name: string; text: string };
  image?: boolean;
  /** What a reply can be explained with on the brain page. */
  memories?: Memories;
  /** Set if it belongs to another chat than the open one. */
  chat?: ChatRef;
  requestId?: string;
}

/** What the history does not know of a message. The page keeps it for the next start of the app, so there is no text in it. */
export interface Label extends Pick<Entry, "role" | "via" | "speaker" | "quote" | "image"> {
  at: number;
  /** Of the message: `textHash`. */
  hash: string;
}

export interface ChatRef {
  /** null: a chat that we do not know, or that does not exist yet. */
  id: string | null;
  title: string;
}

/** A message sent by this app, until its answer is there. */
export interface Outgoing {
  requestId: string;
  /** null: it goes to the new chat, which the service does not have yet. */
  chatId: string | null;
  text: string;
  at: number;
  /** "lost": the connection broke while it waited. Whether it was answered shows when the chat is loaded again. */
  state: "waiting" | "lost" | "failed";
  problem?: string;
  /** Of a failed one: Neuro (probably) still has it, and will read it with the next message of its chat. */
  kept?: boolean;
  /** Of a failed one: the connection was lost while it waited, so nobody said what became of it. `fateOf` tells what is known. */
  lost?: boolean;
  /** When something else was last answered in its chat while it waited: what was stored until then is not this one. */
  after?: number;
  /** Of a failed one: something was answered in its chat since then. Whether this was read with it shows when the chat is loaded. */
  checking?: boolean;
}

export interface ChatState {
  chats: ChatInfo[] | null;
  /** Where turns without a chat go. */
  activeChat: Status["active_chat"] | null;
  /** Since when the service runs. null: not known. */
  startedAt: number | null;
  /** null: a new chat, which is created with its first message. undefined: not known before the list is there. */
  openId: string | null | undefined;
  history: Entry[] | null;
  live: Entry[];
  outgoing: Outgoing[];
  /** By chat. The oldest are first. */
  labels: Record<string, Label[]>;
  /** Chats that got an answer to this app, or an error, while another one was open. */
  unread: string[];
  /** What was shown of the chats that were open before. */
  visited: Record<string, Entry[]>;
  /** Counts up when another chat is opened, but not when the new one gets its id: what is shown stays the same then. */
  view: number;
  /** Counts up when the open chat should be loaded again. */
  reloads: number;
  lastKey: number;
}

export type ChatAction =
  | { type: "listed"; chats: ChatInfo[] }
  | { type: "status"; activeChat: Status["active_chat"]; startedAt?: number | null }
  | { type: "open"; chatId: string | null }
  | { type: "loaded"; chatId: string; messages: HistoryMessage[]; askedAt: number }
  | { type: "send"; requestId: string; chatId: string | null; text: string; at: number; retryOf?: string }
  | { type: "created"; chatId: string; title: string; at: number }
  | { type: "deleted"; chatId: string }
  | { type: "failed"; requestId: string; problem: string }
  | { type: "discard"; requestId: string }
  | { type: "disconnected" }
  | { type: "event"; event: ServiceEvent; at: number };

/**
 * What the page has kept from the last time. A message that waited then may have been answered: the history will tell. But one whose
 * chat was not made yet was never sent, and there is no history that could tell.
 */
export type Kept = Partial<Pick<ChatState, "labels" | "outgoing">> & { openId?: string };

export function initialState({ openId, labels = {}, outgoing = [] }: Kept = {}): ChatState {
  return {
    chats: null, activeChat: null, startedAt: null, openId, history: null, live: [], labels, unread: [], visited: {}, view: 0, reloads: 0, lastKey: 0,
    outgoing: outgoing.map((message) => {
      if (message.state === "failed") return message;
      return message.chatId === null ? { ...message, state: "failed", problem: NOT_SENT } : { ...message, state: "lost" };
    }),
  };
}

export function reduce(state: ChatState, action: ChatAction): ChatState {
  switch (action.type) {
    case "listed": {
      return rescued(withOpenChat(nameChats({ ...state, chats: action.chats, labels: labelsOf(state, action.chats) })));
    }
    case "status":
      return { ...state, activeChat: action.activeChat, startedAt: action.startedAt ?? state.startedAt };
    case "open":
      return openChat(state, action.chatId);
    case "loaded":
      return action.chatId === state.openId ? load(state, action.messages, action.askedAt) : state;
    case "send": {
      const { requestId, chatId, text, at } = action;
      const others = state.outgoing.filter((message) => message.requestId !== action.retryOf);
      return { ...state, outgoing: [...others, { requestId, chatId, text, at, state: "waiting" }] };
    }
    case "created":
      return created(state, action.chatId, action.title, action.at);
    case "deleted":
      return deleted(state, action.chatId);
    case "failed":
      return rescued({
        ...state,
        outgoing: state.outgoing.map((message) =>
          message.requestId === action.requestId ? { ...message, state: "failed", problem: action.problem } : message),
      });
    case "discard":
      return { ...state, outgoing: state.outgoing.filter((message) => message.requestId !== action.requestId) };
    case "disconnected":
      if (!state.outgoing.some((message) => message.state === "waiting")) return state;
      return {
        ...state,
        outgoing: state.outgoing.map((message) => (message.state === "waiting" ? { ...message, state: "lost" } : message)),
      };
    case "event":
      return onEvent(state, action.event, action.at);
  }
}

// ------------------------------------------------------------------ chats

const ofOpenChat = (entry: Entry) => !entry.chat;
const isEmpty = (chat: ChatInfo) => chat.message_count === 0 && chat.title === EMPTY_TITLE;

function openChat(state: ChatState, chatId: string | null): ChatState {
  if (chatId === state.openId) return state;
  const visited = state.openId && state.history
    ? { ...state.visited, [state.openId]: [...state.history, ...state.live.filter(ofOpenChat)] }
    : state.visited;
  return {
    ...state, openId: chatId, history: chatId === null ? [] : (visited[chatId] ?? null), live: [], visited, view: state.view + 1,
    unread: state.unread.filter((id) => id !== chatId),
  };
}

/** Opens the newest chat if the open one is not in the list: there was none yet, or it was deleted. */
function withOpenChat(state: ChatState): ChatState {
  const chats = state.chats ?? [];
  if (state.openId === null || chats.some((chat) => chat.chat_id === state.openId)) return state;
  return openChat(state, chats.find((chat) => !isEmpty(chat))?.chat_id ?? null);
}

/** The user deleted it here, so what failed in it goes too, instead of moving to another chat. */
function deleted(state: ChatState, chatId: string): ChatState {
  const next = withOpenChat({
    ...state,
    chats: (state.chats ?? []).filter((chat) => chat.chat_id !== chatId),
    outgoing: state.outgoing.filter((message) => message.chatId !== chatId || message.state === "waiting"),
    unread: state.unread.filter((id) => id !== chatId),
  });
  const { [chatId]: _gone, ...visited } = next.visited;
  return { ...next, visited, labels: labelsOf(next, next.chats ?? []) };
}

function created(state: ChatState, chatId: string, title: string, at: number): ChatState {
  const chat = { chat_id: chatId, title, updated_at: new Date(at).toISOString(), message_count: 0 };
  return {
    ...state,
    openId: state.openId === null ? chatId : state.openId,
    chats: [chat, ...(state.chats ?? []).filter((other) => other.chat_id !== chatId)],
    outgoing: state.outgoing.map((message) =>
      message.chatId === null ? { ...message, chatId, state: message.state === "lost" ? "waiting" : message.state } : message),
  };
}

/**
 * What got no answer in a chat that was deleted meanwhile moves to the open one, or its text would be gone. What Neuro kept of it was
 * for that chat, and the history of the open one cannot tell whether it was answered.
 */
function rescued(state: ChatState): ChatState {
  const { chats, openId = null } = state;
  const isGone = ({ chatId, state: its }: Outgoing) =>
    its !== "waiting" && chatId !== null && !!chats && !chats.some((chat) => chat.chat_id === chatId);
  if (!state.outgoing.some(isGone)) return state;
  return {
    ...state,
    outgoing: state.outgoing.map((message) =>
      isGone(message) ? { ...(message.state === "lost" ? givenUp(message) : message), chatId: openId, kept: false } : message),
  };
}

/** The chat that an event names: by its id, by its title (Discord), or not at all, which means the active one. */
export function findChat({ chats, activeChat }: Pick<ChatState, "chats" | "activeChat">, name: string | null | undefined): ChatRef {
  if (!name && activeChat?.chat_id) return { id: activeChat.chat_id, title: activeChat.title };
  const wanted = name || activeChat?.title;
  // Newest first, so of two chats with this title it is the one that the service takes. Like the service, a title never finds a
  // chat that took it from its first message: or a new chat that begins with the title of a channel's chat would be taken for that.
  const found = chats?.find((chat) => chat.chat_id === wanted) ?? chats?.find((chat) => chat.title === wanted && !chat.auto_title);
  return found ? { id: found.chat_id, title: found.title } : { id: null, title: wanted ?? "unknown" };
}

/** Entries of a chat that is new, or has a new title, came before we knew. */
function nameChats(state: ChatState): ChatState {
  const live = state.live.map((entry) => {
    if (!entry.chat) return entry;
    const chat = findChat(state, entry.chat.id ?? entry.chat.title);
    return chat.id === null || (chat.id === entry.chat.id && chat.title === entry.chat.title) ? entry : { ...entry, chat };
  });
  return { ...state, live };
}

/** For the list: those whose title has every word of the query. An empty chat is left out, unless it is open or a message waits in it. */
export function shownChats({ chats, openId, outgoing }: Pick<ChatState, "chats" | "openId" | "outgoing">, query = ""): ChatInfo[] {
  const inUse = new Set([openId, ...outgoing.map((message) => message.chatId)]);
  const words = query.toLowerCase().split(/\s+/).filter(Boolean);
  return (chats ?? []).filter((chat) => {
    const title = chat.title.toLowerCase();
    return (!isEmpty(chat) || inUse.has(chat.chat_id)) && words.every((word) => title.includes(word));
  });
}

/** Chats of about the same age, in the order they came in. */
export interface ChatGroup {
  label: string;
  chats: ChatInfo[];
}

/**
 * By the local calendar, as people count: what was said last night is from yesterday, however few hours ago. Groups without a chat are
 * left out. Seven days back, so that everything `age` counts in days stands above "Earlier".
 */
export function groupsOf(chats: ChatInfo[], now: number): ChatGroup[] {
  const today = new Date(now);
  const startOf = (daysAgo: number) => new Date(today.getFullYear(), today.getMonth(), today.getDate() - daysAgo).getTime();
  const groups = [
    { label: "Today", from: startOf(0) }, { label: "Yesterday", from: startOf(1) }, { label: "Last 7 days", from: startOf(7) },
    { label: "Earlier", from: -Infinity },
  ].map((group) => ({ ...group, chats: [] as ChatInfo[] }));
  for (const chat of chats) {
    const at = parseTime(chat.updated_at) ?? -Infinity;
    groups.find(({ from }) => at >= from)!.chats.push(chat);
  }
  return groups.filter((group) => group.chats.length);
}

// ------------------------------------------------------------ suggestions

/** Ways to begin a new chat. They only go into the message box, where the user can still change them. */
export const SUGGESTIONS = ["What did we talk about last time?", "Tell me something you remember about me", "Roast my day", "Help me plan tonight"];

/** The draft after a click on one. It takes the place of another one, but never of what the user has typed. */
export function withSuggestion(draft: string, text: string): string {
  const lines = draft.trimEnd().split("\n");
  const last = lines.at(-1)!;
  return [...(last && !SUGGESTIONS.includes(last) ? lines : lines.slice(0, -1)), text].join("\n");
}

// ----------------------------------------------------------------- labels

/** cyrb53: short, and good enough to tell the messages of a few minutes apart. */
export function textHash(text: string): string {
  let [a, b] = [0xdeadbeef, 0x41c6ce57];
  for (const letter of text.trim()) {
    const code = letter.codePointAt(0)!;
    a = Math.imul(a ^ code, 2654435761);
    b = Math.imul(b ^ code, 1597334677);
  }
  a = Math.imul(a ^ (a >>> 16), 2246822507) ^ Math.imul(b ^ (b >>> 13), 3266489909);
  b = Math.imul(b ^ (b >>> 16), 2246822507) ^ Math.imul(a ^ (a >>> 13), 3266489909);
  return (4294967296 * (2097151 & b) + (a >>> 0)).toString(36);
}

/** Those of the chats that still exist. */
function labelsOf({ labels }: ChatState, chats: ChatInfo[]): ChatState["labels"] {
  const gone = Object.keys(labels).filter((id) => !chats.some((chat) => chat.chat_id === id));
  return gone.length ? Object.fromEntries(Object.entries(labels).filter(([id]) => !gone.includes(id))) : labels;
}

function withLabels(labels: ChatState["labels"], chatId: string | null | undefined, entries: Omit<Entry, "key">[]): ChatState["labels"] {
  const added = entries.flatMap(({ role, text, at, via, speaker, quote, image }): Label[] =>
    via && at !== null ? [{ role, at, hash: textHash(text), via, speaker, quote, image }] : []);
  return chatId && added.length ? { ...labels, [chatId]: [...(labels[chatId] ?? []), ...added].slice(-MAX_LABELS) } : labels;
}

function putLabels(history: Entry[], labels: Label[] = []): void {
  if (!labels.length) return;
  const hashes = history.map(({ text }) => textHash(text));
  let next = 0;
  for (const { hash, at, ...label } of labels) {
    const index = history.findIndex((old, i) => i >= next && hashes[i] === hash && old.role === label.role
      && (old.at ?? 0) >= at - STORED_BEFORE_MS && (old.at ?? 0) <= at + STORED_AFTER_MS);
    if (index === -1) continue;
    history[index] = { ...label, ...history[index] };
    next = index + 1;
  }
}

// ------------------------------------------------------------- transcript

function stored(message: HistoryMessage, index: number): Entry {
  const imageOnly = message.role === "user" && message.content === IMAGE_ONLY;
  const image = imageOnly || !!message.image;
  return {
    key: `${STORED}${index}`, role: message.role, text: imageOnly ? "" : message.content, at: parseTime(message.ts),
    ...(image && { image }), ...(message.as && { as: message.as }),
    ...(message.memories && { memories: message.memories }),
  };
}

function isStoredAs(entry: Entry, old: Entry): boolean {
  return old.role === entry.role && old.text.trim() === entry.text.trim()
    && (old.at ?? 0) >= (entry.at ?? 0) - STORED_BEFORE_MS;
}

/** What was shown keeps its key, or the page would build all of it again and lose the place, the focus and the selection. */
function keepKeys(history: Entry[], old: Entry[]): void {
  let next = 0;
  for (const entry of old) {
    const index = history.findIndex((now, i) => i >= next && isStoredAs(entry, now));
    if (index === -1) continue;
    history[index].key = entry.key;
    next = index + 1;
  }
}

/** Two messages with one key would confuse React. The histories of a chat only grow, so this is for a file that somebody has edited. */
function makeUnique(entries: Entry[]): void {
  const used = new Set<string>();
  for (const entry of entries) {
    while (used.has(entry.key)) entry.key += "'";
    used.add(entry.key);
  }
}

/** A lost one that no history has. A service that stops keeps nothing of the turn it breaks off, so it is not said to be kept. */
const givenUp = (message: Outgoing): Outgoing => ({ ...message, state: "failed", problem: NOT_ANSWERED, lost: true });

/** The history replaces what is shown, except for what came in after it was read. Messages of other chats go. */
function load(state: ChatState, messages: HistoryMessage[], askedAt: number): ChatState {
  const history = messages.map(stored);
  keepKeys(history, state.history ?? []);
  putLabels(history, state.labels[state.openId ?? ""]);
  let next = 0;
  const live = state.live.filter(ofOpenChat).filter((entry) => {
    const index = history.findIndex((old, i) => i >= next && isStoredAs(entry, old));
    if (index === -1) return (entry.at ?? 0) >= askedAt;
    history[index] = { ...entry, ...history[index], key: entry.key }; // it keeps its label
    next = index + 1;
    return false;
  });
  // The words of each entry that answers for none of the messages shown. Each answers for one message only, or people could not say
  // the same twice; but an entry can be made of several messages, so only the words of that one are taken out.
  const said = history.filter((entry) => entry.role === "user");
  const free = new Map(said.map((entry) => [entry, entry.key.startsWith(STORED) ? `\n${entry.text}\n` : ""]));
  const outgoing = state.outgoing.flatMap((message): Outgoing[] => {
    if (message.chatId !== state.openId || message.state === "waiting") return [message];
    const words = `\n${message.text.trim()}\n`;
    const since = (entry: Entry) => (entry.at ?? 0) >= message.at - 1000 && (entry.at ?? 0) > (message.after ?? 0);
    // What Neuro kept is not stored by itself if its words were sent again: then the one entry is of both.
    const answered = said.find((entry) => since(entry) && (message.kept ? `\n${entry.text}\n` : free.get(entry)!).includes(words));
    if (answered) {
      if (!message.kept) free.set(answered, free.get(answered)!.replace(words, () => "\n\0\n"));
      if (answered.key.startsWith(STORED)) answered.key = message.requestId;
      return [];
    }
    if (message.state === "failed") return [message.checking ? { ...message, checking: false } : message];
    return [givenUp(message)];
  });
  makeUnique(history);
  return { ...state, history, live, outgoing };
}

/** Whether the history, loaded just now, already ends with this turn, whose event comes only after it was stored. */
function isLoaded(state: ChatState, turn: Entry[]): boolean {
  if (!turn.length || !state.history || state.live.some(ofOpenChat)) return false;
  const endsWith = (after: number) => {
    const end = state.history!.slice(-turn.length - after);
    return end.length === turn.length + after && turn.every((entry, i) => isStoredAs(entry, end[i]));
  };
  // The message of a Discord turn has an event of its own, but is stored with its answer.
  return endsWith(0) || (turn.at(-1)!.role === "user" && endsWith(1));
}

type NewEntry = Omit<Entry, "key"> & { key?: string };

/** Adds what belongs together, all of one chat. */
function append(state: ChatState, entries: NewEntry[], chat?: ChatRef): ChatState {
  let { lastKey } = state;
  const labels = withLabels(state.labels, chat ? chat.id : state.openId, entries);
  const turn = entries.map((entry) => ({ ...entry, key: entry.key ?? `live-${++lastKey}`, ...(chat && { chat }) }));
  if (!chat && isLoaded(state, turn)) return { ...state, labels };
  return { ...state, live: [...state.live, ...turn], labels, lastKey };
}

// ----------------------------------------------------------------- events

function onEvent(state: ChatState, event: ServiceEvent, at: number): ChatState {
  switch (event.type) {
    case "error":
      return onError(state, event);
    case "user_message":
      return onUserMessage(state, event, at);
    case "reply":
    case "proactive":
      return onReply(state, event, at);
    default:
      return state;
  }
}

/** Which of our messages an event answers. Messages sent in quick succession can become one turn. */
function answered(state: ChatState, { request_id, merged = [] }: { request_id?: string | null; merged?: string[] }): Outgoing[] {
  return state.outgoing.filter(({ requestId }) => requestId === request_id || merged.includes(requestId));
}

/** null if it is the open one. */
function otherChat(state: ChatState, name: string | null | undefined): ChatRef | undefined {
  const chat = findChat(state, name);
  return chat.id !== null && chat.id === state.openId ? undefined : chat;
}

function markUnread(state: ChatState, chatId: string | null): string[] {
  return chatId === null || chatId === state.openId || state.unread.includes(chatId) ? state.unread : [...state.unread, chatId];
}

function onError(state: ChatState, event: ErrorEvent): ChatState {
  const mine = answered(state, event);
  const last = mine.at(-1);
  if (!last) return state;
  // They were one turn, so they are one message to try again.
  const failed: Outgoing = {
    ...last, text: mine.map((message) => message.text).join("\n"), state: "failed", problem: problemText(event),
    kept: !NOT_KEPT.has(event.error), lost: false,
  };
  return rescued({
    ...state, unread: markUnread(state, last.chatId),
    outgoing: state.outgoing.flatMap((message) => (message === last ? [failed] : mine.includes(message) ? [] : [message])),
  });
}

function onUserMessage(state: ChatState, event: UserMessageEvent, at: number): ChatState {
  if (answered(state, event).length) return state;
  const { reply_to: replyTo, speaker, source } = event;
  return append(state, [{
    role: "user", text: event.text, at, via: VIA[source] ?? source,
    ...(event.request_id && { requestId: event.request_id }),
    ...(event.has_image && { image: true }),
    ...(speaker?.name && source !== "discord-reaction" && { speaker: speaker.name }), // the text of a reaction names them
    ...(replyTo && { quote: { name: replyTo.author_name || "unknown", text: cut(replyTo.content) } }),
  }], otherChat(state, event.chat_id));
}

function onReply(state: ChatState, event: ReplyEvent, at: number): ChatState {
  const mine = answered(state, event);
  const turn: NewEntry[] = [];
  const text = event.user_text ?? mine.map((message) => message.text).join("\n");
  if ((text || event.has_image) && !isShown(state, event, text)) turn.push(said(event, text, at, mine[0]));
  if (event.reply) {
    turn.push({ role: "assistant", text: event.reply, at, ...(event.input_source === "brief" && { via: VIA.brief }), ...(event.memories && { memories: event.memories }) });
  }
  let next = state;
  let chat: ChatRef | undefined;
  if (mine.length) {
    const { chatId } = mine[0];
    next = { ...state, outgoing: state.outgoing.filter((message) => !mine.includes(message)), unread: markUnread(state, chatId) };
    next = checkOthers(next, event, chatId, at);
    if (chatId !== state.openId) return next; // it is there when that chat is opened
  } else {
    chat = otherChat(state, event.chat_id);
    next = checkOthers(next, event, chat ? chat.id : (state.openId ?? null), at);
  }
  next = append(next, turn, chat);
  // An event does not say which roleplay character speaks, only the history does. Before the first answer nobody knows whether it is one.
  const maybeRoleplay = next.history?.some((entry) => entry.as) || !next.history?.some((entry) => entry.role === "assistant");
  return !chat && maybeRoleplay ? { ...next, reloads: next.reloads + 1 } : next;
}

/**
 * An answer in a chat may also have been to what failed there before: then it is in the history now, and must not be sent again.
 * It was not to what still waits there.
 */
function checkOthers(state: ChatState, event: ReplyEvent, chatId: string | null, at: number): ChatState {
  const others = state.outgoing.filter((message) => message.chatId === chatId && message.state !== "lost");
  if (event.type !== "reply" || chatId === null || !others.length) return state;
  const failed = others.some((message) => message.state === "failed");
  return {
    ...state, reloads: failed && chatId === state.openId ? state.reloads + 1 : state.reloads,
    outgoing: state.outgoing.map((message) =>
      !others.includes(message) ? message : message.state === "failed" ? { ...message, checking: true } : { ...message, after: at }),
  };
}

/** Whether a "user_message" event has already shown it. Those come only from Discord. */
function isShown(state: ChatState, event: ReplyEvent, text: string): boolean {
  return event.input_source.startsWith("discord") && state.live.some((entry) =>
    entry.role === "user" && entry.text === text && entry.requestId === (event.request_id ?? undefined));
}

/** `mine`: the first of our messages in it. Its bubble goes on as this one. */
function said(event: ReplyEvent, text: string, at: number, mine?: Outgoing): NewEntry {
  const fromDiscord = event.input_source.startsWith("discord");
  const isScreenshot = event.has_image && !fromDiscord && event.input_source !== "watch"; // whatever its source says
  const via = mine ? undefined : isScreenshot ? VIA.screenshot : VIA[event.input_source];
  return {
    role: "user", text, at, ...(mine && { key: mine.requestId }), ...(via && { via }), ...(event.request_id && { requestId: event.request_id }),
    ...(event.has_image && fromDiscord && { image: true }),
  };
}

export function problemText({ error, detail }: Pick<ErrorEvent, "error" | "detail">): string {
  return PROBLEMS[error] ?? `Neuro could not answer: ${detail ?? error}`;
}

// ---------------------------------------------------------------- to show

export const entriesOf = ({ history, live }: Pick<ChatState, "history" | "live">): Entry[] => [...(history ?? []), ...live];

/** What was sent to the open chat and is not answered. */
export const unansweredOf = ({ outgoing, openId }: Pick<ChatState, "outgoing" | "openId">): Outgoing[] =>
  outgoing.filter((message) => message.chatId === openId);

/** What the transcript is made of, in order: one list, so that a message stays the same element when it is answered. `sent`: until then. */
export type Block =
  | { kind: "day"; key: string; label: string }
  | { kind: "message"; key: string; entry: Entry; sent?: Outgoing }
  | { kind: "other"; key: string; chat: ChatRef; entries: Entry[] };

/** The messages with the days between them. Those of other chats that came one after the other are together. */
export function blocksOf(entries: Entry[], unanswered: Outgoing[], now: number): Block[] {
  const blocks: Block[] = [];
  const days = new Map<string, number>(); // how often each came, for the clock can be put back
  let day = "";
  const enter = (at: number) => {
    const its = new Date(at).toDateString();
    if (its === day) return;
    day = its;
    const times = (days.get(its) ?? 0) + 1;
    days.set(its, times);
    blocks.push({ kind: "day", key: `day-${its}${times > 1 ? `-${times}` : ""}`, label: dayLabel(at, now) });
  };
  for (const entry of entries) {
    if (entry.at !== null) enter(entry.at);
    const last = blocks.at(-1);
    if (!entry.chat) blocks.push({ kind: "message", key: entry.key, entry });
    else if (last?.kind === "other" && last.chat.id === entry.chat.id && last.chat.title === entry.chat.title) last.entries.push(entry);
    else blocks.push({ kind: "other", key: `other-${entry.key}`, chat: entry.chat, entries: [entry] });
  }
  const latest = entries.at(-1)?.at ?? 0;
  for (const message of unanswered) {
    if (message.at >= latest) enter(message.at); // one that failed days ago stands at the end, without a day of its own
    const { requestId: key, text, at } = message;
    blocks.push({ kind: "message", key, entry: { key, role: "user", text, at }, sent: message });
  }
  return blocks;
}

/** Whether Neuro reads it right now with a later message, or may just have done so. Sent again, it would be answered twice. */
export const isBeingRead = (message: Outgoing, unanswered: Outgoing[]): boolean =>
  message.state === "failed"
  && (!!message.checking || (!!(message.kept || message.lost) && unanswered.some(({ state }) => state === "waiting")));

/**
 * What became of a failed message. "kept": Neuro reads it with the next one of its chat. "coming": only the connection was lost, as far
 * as we know, so she may be answering it now. The service does not say what it works on, so this is for as long as a turn can take.
 * "unknown": it can have failed there, and be kept. "gone": she does not have it, which is also so once another service runs.
 */
export function fateOf({ kept, lost, at }: Outgoing, startedAt: number | null, now: number): "kept" | "coming" | "unknown" | "gone" {
  if (kept) return "kept";
  if (!lost || (startedAt !== null && startedAt > at)) return "gone";
  return now < at + STILL_COMING_MS ? "coming" : "unknown";
}

function cut(text: string): string {
  const letters = [...text.trim().replace(/\s+/g, " ")]; // not half an emoji
  return letters.length > QUOTE_CHARS ? `${letters.slice(0, QUOTE_CHARS).join("")}…` : letters.join("");
}

const REACTION = /^\[(.+? reacted \S+) to your message: "(.*)"\]$/s; // built by discord_bot/bridge.py

/** `[NAME reacted EMOJI to your message: "..."]` as a sentence; any other text as it is. */
export function plainReaction(text: string): string {
  const match = REACTION.exec(text.trim());
  return match ? `${match[1]} to “${cut(match[2])}”` : text;
}

const times = new Intl.DateTimeFormat("en-GB", { timeStyle: "short" });
const days = new Intl.DateTimeFormat("en-GB", { weekday: "short", day: "numeric", month: "short" });
const dates = new Intl.DateTimeFormat("en-GB", { day: "numeric", month: "short" });
const daysOfYear = new Intl.DateTimeFormat("en-GB", { weekday: "short", day: "numeric", month: "short", year: "numeric" });

export const timeLabel = (at: number) => times.format(at);

/** How long ago, as short as it gets: there is little room next to a title. */
export function age(at: number, now: number): string {
  const minutes = Math.floor((now - at) / 60_000);
  if (minutes < 1) return "now";
  if (minutes < 60) return `${minutes} min`;
  if (minutes < 24 * 60) return `${Math.floor(minutes / 60)} h`;
  return minutes < 7 * 24 * 60 ? `${Math.floor(minutes / 60 / 24)} d` : dates.format(at);
}

export function dayLabel(at: number, now: number): string {
  const [day, today, yesterday] = [new Date(at), new Date(now), new Date(now)];
  yesterday.setDate(yesterday.getDate() - 1);
  if (day.toDateString() === today.toDateString()) return "Today";
  if (day.toDateString() === yesterday.toDateString()) return "Yesterday";
  return (day.getFullYear() === today.getFullYear() ? days : daysOfYear).format(at);
}
