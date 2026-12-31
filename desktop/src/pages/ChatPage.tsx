import {
  createContext, type CSSProperties, type KeyboardEvent, memo, type ReactNode, useCallback, useContext, useEffect, useLayoutEffect, useMemo, useReducer, useRef, useState,
} from "react";

import { ApiError } from "../lib/api";
import {
  age, blocksOf, entriesOf, type Entry, fateOf, groupsOf, initialState, isBeingRead, type Outgoing, plainReaction, reduce, shownChats, SUGGESTIONS,
  timeLabel, unansweredOf, withSuggestion,
} from "../lib/chat";
import { parseTime } from "../lib/format";
import { Icon } from "../lib/icons";
import { type Drafts, keep, readKept } from "../lib/kept";
import { CopyButton, Markdown } from "../lib/markdown";
import { Loading } from "../lib/loading";
import { arrive, useReorder } from "../lib/motion";
import type { Jump } from "../lib/palette";
import { useService } from "../lib/service";
import { useToast } from "../lib/toast";
import type { ChatInfo } from "../lib/types";
import "./chat.css";

const NEW = ""; // key of the draft of a chat that does not exist yet
const UNREACHABLE = "Neuro's service does not answer.";
const SHOWN = 200; // messages; the ones before come with a button
const STEP = 100; // the first one shown moves on in steps, not with each new message
const AT_END_PX = 48;

const textOf = (error: unknown) => (error instanceof Error && error.message ? error.message : UNREACHABLE);

/** Opens the brain page with the memories behind a reply. */
const Explain = createContext<(entry: Entry) => void>(() => {});

interface ChatPageProps {
  active: boolean;
  jump?: Jump | null;
  onBrain: () => void;
}

export default function ChatPage({ active, jump = null, onBrain }: ChatPageProps) {
  const { info, api, connected, sendChat, subscribe } = useService();
  const [kept] = useState(readKept);
  const [state, dispatch] = useReducer(reduce, kept, initialState);
  const [drafts, setDrafts] = useState<Drafts>(kept.drafts);
  const [listProblem, setListProblem] = useState<string | null>(null);
  const [loadProblem, setLoadProblem] = useState<string | null>(null);
  const [attempt, setAttempt] = useState(0);
  const [toDelete, setToDelete] = useState<ChatInfo | null>(null);
  const toast = useToast();
  const composer = useRef<HTMLTextAreaElement>(null);
  const listRequest = useRef(0);
  const creating = useRef<Promise<string> | null>(null);
  const { openId } = state;

  const refreshChats = useCallback(async () => {
    if (!api) return;
    const request = ++listRequest.current;
    try {
      const chats = await api.chats();
      if (request !== listRequest.current) return;
      dispatch({ type: "listed", chats });
      setListProblem(null);
    } catch (error) {
      if (request === listRequest.current) setListProblem(textOf(error));
    }
  }, [api]);

  /** Where turns without a chat go, and since when the service runs. Nothing waits for it, so it may fail. */
  const refreshActive = useCallback(
    () => api?.status().then(
      ({ active_chat, service_started_at }) =>
        dispatch({ type: "status", activeChat: active_chat, startedAt: parseTime(service_started_at) }), () => {}) ?? Promise.resolve(),
    [api],
  );

  useEffect(
    () =>
      subscribe((event) => {
        const at = Date.now();
        const place = () => {
          dispatch({ type: "event", event, at });
          if (event.type === "reply" || event.type === "proactive") void refreshChats(); // the order, and the title of a new chat
        };
        // Without a chat it belongs to the active one, which the settings can change at any time.
        if (event.type === "error" || event.chat_id) place();
        else void refreshActive().then(place);
      }),
    [subscribe, refreshChats, refreshActive],
  );

  useEffect(() => {
    if (!connected || !api) {
      dispatch({ type: "disconnected" });
      return;
    }
    void refreshChats();
    void refreshActive();
  }, [api, connected, refreshChats, refreshActive]);

  // Also after each new connection: something may have been said meanwhile.
  useEffect(() => {
    setLoadProblem(null);
    if (!connected || !api || !openId) return;
    let current = true;
    const askedAt = Date.now();
    api.messages(openId).then(
      (messages) => current && dispatch({ type: "loaded", chatId: openId, messages, askedAt }),
      (error) => {
        if (!current) return;
        if (error instanceof ApiError && error.status === 404) void refreshChats(); // deleted: the list opens another one
        else setLoadProblem(textOf(error));
      },
    );
    return () => {
      current = false;
    };
  }, [api, connected, openId, state.reloads, attempt, refreshChats]);

  useEffect(() => {
    if (openId) keep("open", openId);
  }, [openId]);
  useEffect(() => keep("labels", state.labels), [state.labels]);
  useEffect(() => keep("outgoing", state.outgoing), [state.outgoing]);
  useEffect(() => keep("drafts", drafts), [drafts]);

  useEffect(() => {
    if (active) composer.current?.focus();
  }, [active, openId]);

  const explain = useCallback(({ text, memories }: Entry) => {
    if (!api || !memories) return;
    api.explain(text, memories).then(onBrain, (error) => toast(textOf(error), { bad: true })); // the page asks for it when it opens
  }, [api, onBrain, toast]);

  const open = useCallback((chatId: string | null) => {
    dispatch({ type: "open", chatId });
    composer.current?.focus();
  }, []);
  useEffect(() => {
    if (!jump) return;
    open(jump.target === "new" ? null : jump.target);
  }, [jump?.seq, open]);

  useEffect(() => {
    if (!active) return;
    const onKey = (event: globalThis.KeyboardEvent) => {
      if (!event.ctrlKey || event.shiftKey || event.altKey || event.key.toLowerCase() !== "n") return;
      event.preventDefault();
      if (!event.repeat && !document.querySelector("dialog[open]")) open(null); // not behind a question or the search
    };
    window.addEventListener("keydown", onKey);
    return () => window.removeEventListener("keydown", onKey);
  }, [active, open]);

  /** The service gets a new chat only now that there is a message for it. All messages sent meanwhile go into the same one. */
  const createChat = useCallback(() => {
    creating.current ??= (api ? api.newChat() : Promise.reject(new Error(UNREACHABLE)))
      .then(({ chat_id, title }) => {
        dispatch({ type: "created", chatId: chat_id, title, at: Date.now() });
        setDrafts(({ [NEW]: typed = "", ...others }) => ({ ...others, [chat_id]: typed }));
        void refreshChats();
        return chat_id;
      })
      .finally(() => {
        creating.current = null;
      });
    return creating.current;
  }, [api, refreshChats]);

  const send = useCallback(
    async (text: string, chatId: string | null, retryOf?: string) => {
      const requestId = crypto.randomUUID();
      dispatch({ type: "send", requestId, chatId, text, at: Date.now(), retryOf });
      try {
        const chat_id = chatId ?? (await createChat());
        if (!sendChat({ text, chat_id, request_id: requestId })) throw new Error(UNREACHABLE);
      } catch (error) {
        dispatch({ type: "failed", requestId, problem: textOf(error) });
      }
    },
    [createChat, sendChat],
  );
  // Both take away the button that had the focus.
  const retry = useCallback(
    ({ text, chatId, requestId }: Outgoing) => {
      void send(text, chatId, requestId);
      composer.current?.focus();
    },
    [send],
  );
  const discard = useCallback(({ requestId }: Outgoing) => {
    dispatch({ type: "discard", requestId });
    composer.current?.focus();
  }, []);

  const closeDialog = useCallback(() => setToDelete(null), []);
  // The tray can open another page. A modal dialog in a hidden page is not seen, but still blocks everything else.
  useEffect(() => {
    if (!active) closeDialog();
  }, [active, closeDialog]);
  /** Throws a text for the user. */
  const deleteChat = async ({ chat_id: chatId }: ChatInfo) => {
    if (!api) throw new Error(UNREACHABLE);
    try {
      await api.deleteChat(chatId);
    } catch (error) {
      if (error instanceof ApiError && error.code === "http_404") throw new Error("Neuro is an older version. Restart her, then try again.");
      if (!(error instanceof ApiError && error.code === "not_found")) throw error; // else it is gone already
    }
    dispatch({ type: "deleted", chatId });
    setDrafts(({ [chatId]: _gone, ...others }) => others);
    setToDelete(null);
    toast("Chat deleted.");
    void refreshChats();
    composer.current?.focus();
  };

  const { history, live, outgoing, chats, unread } = state;
  const entries = useMemo(() => entriesOf({ history, live }), [history, live]);
  const unanswered = useMemo(() => unansweredOf({ outgoing, openId: openId ?? null }), [outgoing, openId]);

  const key = openId ?? NEW;
  const draft = drafts[key] ?? "";
  /** It is a draft like any other then, and only the user sends it. */
  const suggest = useCallback(
    (text: string) => {
      setDrafts((old) => ({ ...old, [key]: withSuggestion(old[key] ?? "", text) }));
      composer.current?.focus();
    },
    [key],
  );
  const down = info?.state === "down";
  const offline = connected ? null : down ? "Neuro's service is not running. You can send again once it is back." : "Connecting to Neuro…";
  const title = openId === null ? "New chat" : (chats?.find((chat) => chat.chat_id === openId)?.title ?? "");

  return (
    <div className="chat">
      <ChatList
        chats={chats} openId={openId} outgoing={outgoing} unread={unread} problem={connected ? listProblem : null} loading={!offline}
        onOpen={open} onRetry={refreshChats} onDelete={connected ? setToDelete : undefined}
      />
      {active && toDelete && (
        <DeleteDialog
          key={toDelete.chat_id} chat={toDelete} isActive={toDelete.chat_id === state.activeChat?.chat_id}
          onDelete={deleteChat} onClose={closeDialog}
        />
      )}
      <section className="conversation" aria-label={title || "Chat"}>
        <header><h2 key={state.view} className="measure tab-enter" title={title}>{title}</h2></header>
        {loadProblem && (
          <p className="notice bad" role="alert">
            <span>The messages could not be loaded. {loadProblem}</span>
            <button className="btn small" onClick={() => setAttempt((n) => n + 1)}>Try again</button>
          </p>
        )}
        <Explain value={explain}><Transcript
          key={state.view} entries={entries} unanswered={unanswered} startedAt={state.startedAt} connected={connected} isNew={openId === null}
          loading={history === null && !loadProblem} offline={offline} onRetry={retry} onDiscard={discard} onOpen={open} onSuggest={suggest}
        /></Explain>
        <Composer
          ref={composer} text={draft} offline={offline} ready={openId !== undefined}
          onChange={(text) => setDrafts((old) => ({ ...old, [key]: text }))}
          onSend={(text) => {
            if (openId === undefined) return;
            setDrafts((old) => ({ ...old, [key]: "" }));
            void send(text, openId);
          }}
        />
      </section>
    </div>
  );
}

// ------------------------------------------------------------------ chats

interface ChatListProps {
  chats: ChatInfo[] | null;
  openId: string | null | undefined;
  outgoing: Outgoing[];
  unread: string[];
  problem: string | null;
  loading: boolean;
  onOpen: (chatId: string | null) => void;
  onRetry: () => void;
  /** Not there while nothing can be deleted. */
  onDelete?: (chat: ChatInfo) => void;
}

const ChatList = memo(function ChatList(props: ChatListProps) {
  const { chats, openId, outgoing, unread, problem, loading, onOpen, onRetry, onDelete } = props;
  const [query, setQuery] = useState("");
  const now = useNow();
  const shown = useMemo(() => shownChats({ chats, openId, outgoing }, query), [chats, openId, outgoing, query]);
  const groups = useMemo(() => groupsOf(shown, now), [shown, now]);
  const headed = query === "" && groups.length > 1;
  const reachable = shown.some((chat) => chat.chat_id === openId) ? openId : groups[0]?.chats[0].chat_id; // with Tab; the arrow keys reach the rest

  const list = useRef<HTMLUListElement>(null);
  // With the headings: one that comes or goes moves the rows below it too.
  const order = groups.flatMap(({ label, chats }) => [headed && label, ...chats.map((chat) => chat.chat_id)]).join(" ");
  useReorder(list, order, query !== "");

  const onArrow = (event: KeyboardEvent<HTMLUListElement>) => {
    const step = { ArrowDown: 1, ArrowUp: -1 }[event.key];
    if (!step) return;
    event.preventDefault();
    const buttons = [...event.currentTarget.querySelectorAll<HTMLButtonElement>("button.open")];
    const current = buttons.findIndex((button) => button.parentElement!.contains(document.activeElement));
    buttons[current + step]?.focus();
  };

  let note: string | null = null;
  if (chats && !shown.length) note = query ? "No chat has this title." : "No chats yet.";

  const row = (chat: ChatInfo) => {
    const { chat_id: id, title, updated_at } = chat;
    return (
      <li key={id} data-id={id}>
        <button
          className="open" aria-current={id === openId ? "true" : undefined} tabIndex={id === reachable ? 0 : -1} title={title}
          onClick={() => onOpen(id)}
          onKeyDown={(event) => event.key === "Delete" && onDelete?.(chat)}
        >
          <span className="title">{title}</span>
          {unread.includes(id) && <span className="unread"><span className="visually-hidden">Something new</span></span>}
          <span className="when">{age(parseTime(updated_at) ?? now, now)}</span>
        </button>
        {onDelete && (
          <button
            className="delete" aria-label={`Delete chat: ${title}`} title="Delete" tabIndex={id === reachable ? 0 : -1}
            onClick={() => onDelete(chat)}
          >
            <Icon name="delete" size={14} />
          </button>
        )}
      </li>
    );
  };

  return (
    <aside className="chats">
      <header>
        <h1>Chats</h1>
        <button className="btn small" onClick={() => onOpen(null)} title="New chat (Ctrl+N)">New chat</button>
      </header>
      <input
        type="search" className="input" placeholder="Search" aria-label="Search chats by title" value={query}
        onChange={(event) => setQuery(event.target.value)}
      />
      {problem && (
        <p className="notice bad" role="alert">
          <span>The chats could not be loaded. {problem}</span>
          <button className="btn small" onClick={onRetry}>Try again</button>
        </p>
      )}
      {!chats && loading && !problem && <Loading />}
      {note && <p className="empty">{note}</p>}
      <ul ref={list} aria-label="Chats" onKeyDown={onArrow}>
        {/* One list, not one for each group: a chat that changes its group stays the same element. */}
        {groups.flatMap(({ label, chats }) => [headed && <li key={`group ${label}`} className="group">{label}</li>, ...chats.map(row)])}
      </ul>
    </aside>
  );
});

interface DeleteDialogProps {
  chat: ChatInfo;
  /** Whether turns without a chat go there. */
  isActive: boolean;
  onDelete: (chat: ChatInfo) => Promise<void>;
  onClose: () => void;
}

function DeleteDialog({ chat, isActive, onDelete, onClose }: DeleteDialogProps) {
  const dialog = useRef<HTMLDialogElement>(null);
  const [busy, setBusy] = useState(false);
  const [problem, setProblem] = useState<string | null>(null);
  useEffect(() => {
    dialog.current?.showModal();
  }, []);
  const confirm = async () => {
    if (busy) return;
    setBusy(true);
    setProblem(null);
    try {
      await onDelete(chat);
    } catch (error) {
      setProblem(textOf(error));
      setBusy(false);
    }
  };
  return (
    <dialog ref={dialog} className="dialog" aria-labelledby="delete-title" aria-describedby="delete-text" onClose={onClose}>
      <h2 id="delete-title">Delete “{chat.title}”?</h2>
      <div id="delete-text">
        <p>Its messages are deleted for good. What Neuro remembers from it stays, and so do the copies in your backups.</p>
        {isActive && <p>This is Neuro's main chat. The next message for it starts a new one with the same name.</p>}
      </div>
      {problem && <p className="notice bad" role="alert"><span>{problem}</span></p>}
      <footer>
        <button className="btn" autoFocus onClick={() => dialog.current?.close()}>Cancel</button>
        <button className="btn danger" aria-disabled={busy} onClick={() => void confirm()}>Delete</button>
      </footer>
    </dialog>
  );
}

function useNow(): number {
  const [now, setNow] = useState(Date.now);
  useEffect(() => {
    const timer = window.setInterval(() => setNow(Date.now()), 60_000);
    return () => window.clearInterval(timer);
  }, []);
  return now;
}

// ------------------------------------------------------------- transcript

interface TranscriptProps {
  entries: Entry[];
  unanswered: Outgoing[];
  /** Since when the service runs. */
  startedAt: number | null;
  connected: boolean;
  isNew: boolean;
  loading: boolean;
  /** Why nothing comes now. */
  offline: string | null;
  onRetry: (message: Outgoing) => void;
  onDiscard: (message: Outgoing) => void;
  onOpen: (chatId: string) => void;
  /** Puts a text into the message box. */
  onSuggest: (text: string) => void;
}

const Transcript = memo(function Transcript(props: TranscriptProps) {
  const { entries, unanswered, startedAt, connected, isNew, loading, offline, onRetry, onDiscard, onOpen, onSuggest } = props;
  const [limit, setLimit] = useState(SHOWN);
  const atEnd = useRef(true);
  const shownFrom = useRef(0);
  const due = entries.length <= limit ? 0 : Math.floor((entries.length - limit) / STEP) * STEP;
  const first = atEnd.current ? due : Math.min(due, shownFrom.current); // nothing goes while the user may be reading it
  const { box, content, behind, toEnd, keepPlace } = useStickyEnd(entries.length, first, atEnd);
  const sent = useRef(new Set<string>());
  useLayoutEffect(() => {
    shownFrom.current = first;
    const isNew = unanswered.some((message) => !sent.current.has(message.requestId));
    sent.current = new Set(unanswered.map((message) => message.requestId));
    if (isNew) toEnd(); // what the user sends is always seen
  }, [first, unanswered, toEnd]);

  const shown = useMemo(() => (first ? entries.slice(first) : entries), [entries, first]);
  const empty = !entries.length && !unanswered.length;
  return (
    <div className="transcript">
      <div className="scroll" ref={box} tabIndex={0} role="log" aria-label="Messages" aria-busy={loading}>
        <div className="measure" ref={content}>
          {first > 0 && (
            <button
              className="btn earlier"
              onClick={() => {
                keepPlace();
                setLimit((n) => n + SHOWN);
              }}
            >
              Show earlier messages
            </button>
          )}
          {empty && (loading ? (offline ? <p className="empty">{offline}</p> : <Loading rows={5} />) : (
            <div className="empty">
              <h2 className="rise">{isNew ? "Say something" : "Nothing here yet"}</h2>
              <p className="rise">{isNew ? "The chat begins with your first message." : "Nothing was said in this chat so far."}</p>
              {isNew && (
                <div className="ideas" role="group" aria-label="Suggestions">
                  {SUGGESTIONS.map((text, place) => (
                    <button key={text} className="btn rise" style={{ "--i": 6 + place * 2 } as CSSProperties} onClick={() => onSuggest(text)}>{text}</button>
                  ))}
                </div>
              )}
            </div>
          ))}
          <Entries entries={shown} {...{ unanswered, startedAt, connected, onRetry, onDiscard, onOpen }} />
          {unanswered.some((message) => message.state === "waiting") && (
            <p className="thinking"><span className="visually-hidden">Neuro is thinking</span><span className="orb" /><i /><i /><i /></p>
          )}
        </div>
      </div>
      {behind && (
        <button
          className="btn newer"
          onClick={() => {
            toEnd();
            box.current?.focus({ preventScroll: true }); // the button goes
          }}
        >
          New messages ↓
        </button>
      )}
    </div>
  );
});

/**
 * Keeps the end in view while the user is there, also when the size changes or the page was hidden. Otherwise `behind` tells of new entries.
 * `keepPlace` before adding older ones on top.
 */
function useStickyEnd(count: number, first: number, atEnd: React.RefObject<boolean>) {
  const box = useRef<HTMLDivElement>(null);
  const content = useRef<HTMLDivElement>(null);
  const fromEnd = useRef<number | null>(null);
  const known = useRef(count);
  const [behind, setBehind] = useState(false);

  const toEnd = useCallback(() => {
    atEnd.current = true;
    setBehind(false);
    if (box.current) box.current.scrollTop = box.current.scrollHeight;
  }, []);

  useEffect(() => {
    const scroller = box.current!;
    let top = scroller.scrollTop;
    const onScroll = () => {
      const up = scroller.scrollTop < top;
      top = scroller.scrollTop;
      if (scroller.scrollHeight - scroller.scrollTop - scroller.clientHeight < AT_END_PX) {
        atEnd.current = true;
        setBehind(false);
      } else if (up) atEnd.current = false; // else it is the text that got longer, and the size observer follows it
    };
    const sizes = new ResizeObserver(() => {
      if (atEnd.current) scroller.scrollTop = scroller.scrollHeight;
    });
    scroller.addEventListener("scroll", onScroll, { passive: true });
    sizes.observe(scroller);
    sizes.observe(content.current!);
    return () => {
      scroller.removeEventListener("scroll", onScroll);
      sizes.disconnect();
    };
  }, []);

  useEffect(() => {
    if (count > known.current && !atEnd.current) setBehind(true);
    known.current = count;
  }, [count]);

  const keepPlace = useCallback(() => {
    fromEnd.current = box.current!.scrollHeight - box.current!.scrollTop;
  }, []);
  useLayoutEffect(() => {
    if (fromEnd.current === null) return;
    box.current!.scrollTop = box.current!.scrollHeight - fromEnd.current;
    fromEnd.current = null;
  }, [first]);

  return { box, content, behind, toEnd, keepPlace };
}

interface EntriesProps extends Pick<TranscriptProps, "entries" | "unanswered" | "startedAt" | "connected" | "onRetry" | "onDiscard" | "onOpen"> {}

/** The messages, with the days between them. Those of other chats are set apart, under the name of their chat. */
const Entries = memo(function Entries({ entries, unanswered, startedAt, connected, onRetry, onDiscard, onOpen }: EntriesProps) {
  const now = useNow();
  const blocks = useMemo(() => blocksOf(entries, unanswered, now), [entries, unanswered, now]);
  return blocks.map((block) => {
    if (block.kind === "day") return <p key={block.key} className="day">{block.label}</p>;
    if (block.kind === "other") {
      const { chat } = block;
      return (
        <section key={block.key} className="other" aria-label={`Another chat: ${chat.title}`}>
          <p className="where">
            In another chat:{" "}
            {chat.id ? <button type="button" title="Open this chat" onClick={() => onOpen(chat.id!)}>{chat.title}</button> : chat.title}
          </p>
          {block.entries.map((entry) => <Message key={entry.key} entry={entry} />)}
        </section>
      );
    }
    const { key, entry, sent } = block;
    return (
      <Message key={key} entry={entry} state={sent?.state}>
        {sent && (
          <Unanswered
            message={sent} connected={connected} beingRead={isBeingRead(sent, unanswered)} fate={fateOf(sent, startedAt, now)}
            {...{ onRetry, onDiscard }}
          />
        )}
      </Message>
    );
  });
});

/** `children`: what stands under it in place of the time, as long as it has no answer. */
const Message = memo(function Message({ entry, state = "", children }: { entry: Entry; state?: Outgoing["state"] | ""; children?: ReactNode }) {
  const { role, text, at, via, speaker, quote, image } = entry;
  const label = [entry.as, via, speaker, image && "Image"].filter(Boolean).join(" · ");
  const explain = useContext(Explain);
  const element = useRef<HTMLElement>(null);
  useLayoutEffect(() => arrive(element.current!, entry), []); // only what is new at the time
  return (
    <article ref={element} className={`message ${role === "user" ? "user" : "neuro"} ${state}`}>
      <span className="visually-hidden">{role === "user" ? "You:" : "Neuro:"}</span>
      {label && <p className="label">{label}</p>}
      {(text || quote) && (
        <div className="body">
          {quote && <p className="quote">Replying to {quote.name}: “{quote.text}”</p>}
          {role === "user" ? text && <p>{plainReaction(text)}</p> : <Markdown text={text} />}
        </div>
      )}
      <footer role={children ? "status" : undefined}>
        {children || (
          <>
            {at !== null && <time dateTime={new Date(at).toISOString()}>{timeLabel(at)}</time>}
            {role === "assistant" && <CopyButton text={text} label="Copy message" />}
            {entry.memories && (
              <button type="button" className="copy" onClick={() => explain(entry)} aria-label="Why did you say that?" title="Show the memories behind this on the brain">
                Why?
              </button>
            )}
          </>
        )}
      </footer>
    </article>
  );
});

interface UnansweredProps {
  message: Outgoing;
  connected: boolean;
  beingRead: boolean;
  fate: ReturnType<typeof fateOf>;
  onRetry: (message: Outgoing) => void;
  onDiscard: (message: Outgoing) => void;
}

function Unanswered({ message, connected, beingRead, fate, onRetry, onDiscard }: UnansweredProps) {
  if (message.state === "waiting") return null;
  if (message.state === "lost") return <span>The connection was lost. Neuro may have answered: this is checked once it is back.</span>;
  return (
    <>
      <span className="reason">{fate === "coming" ? "The connection was lost. Neuro may still answer this." : message.problem}</span>
      <button
        className="btn" disabled={!connected || beingRead || fate === "coming"} onClick={() => onRetry(message)}
        title={beingRead ? `Neuro ${fate === "kept" ? "reads" : "may read"} it with your next message`
          : fate === "coming" ? "Possible in a few minutes, if there is no answer: now it could be answered twice" : undefined}
      >
        Retry
      </button>
      {fate !== "gone" ? (
        <button
          className="btn plain" onClick={() => onDiscard(message)}
          title={fate === "kept" ? "Only hides it: Neuro still reads it with your next message" : "Only hides it: Neuro may still have it"}
        >
          Hide
        </button>
      ) : <button className="btn plain" onClick={() => onDiscard(message)}>Discard</button>}
    </>
  );
}

// --------------------------------------------------------------- composer

interface ComposerProps {
  ref: React.Ref<HTMLTextAreaElement>;
  text: string;
  /** Why nothing can be sent now. */
  offline: string | null;
  ready: boolean;
  onChange: (text: string) => void;
  onSend: (text: string) => void;
}

function Composer({ ref, text, offline, ready, onChange, onSend }: ComposerProps) {
  const canSend = ready && !offline && text.trim() !== "";
  const submit = () => {
    if (canSend) onSend(text.trim());
  };
  const onKeyDown = (event: KeyboardEvent) => {
    // While an input method composes, Enter picks a word. Some report that only as key code 229.
    if (event.key !== "Enter" || event.shiftKey || event.nativeEvent.isComposing || event.keyCode === 229) return;
    event.preventDefault();
    submit();
  };
  return (
    <form
      className="composer"
      onSubmit={(event) => {
        event.preventDefault();
        submit();
      }}
    >
      <div className="measure">
        <div className="field">
          <textarea
            ref={ref} rows={1} placeholder="Message Neuro" aria-label="Message Neuro" aria-describedby="chat-offline"
            value={text} onChange={(event) => onChange(event.target.value)} onKeyDown={onKeyDown}
          />
          <button className="btn primary send" aria-label="Send" title="Send (Enter)" disabled={!canSend}><Icon name="send" /></button>
        </div>
        <p id="chat-offline" role="status">{offline}</p>
      </div>
    </form>
  );
}
