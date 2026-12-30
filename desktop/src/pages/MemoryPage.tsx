import { type CSSProperties, memo, useCallback, useDeferredValue, useEffect, useLayoutEffect, useMemo, useRef, useState } from "react";
import { flushSync } from "react-dom";

import { type Api, ApiError, readProblem } from "../lib/api";
import {
  ago, count, dateTime, factLabels, type FactSort, number, parseTime, searchFacts, searchTalks, shorten, sortFacts,
} from "../lib/format";
import { Loading } from "../lib/loading";
import { fadeIn, fadeOut, useEntering } from "../lib/motion";
import { type Jump, memoryOf } from "../lib/palette";
import { useService } from "../lib/service";
import { useToast } from "../lib/toast";
import { commonTopics, countTopics, hueOf, withTopic } from "../lib/topics";
import type { Fact, FactAction, FactList, Talk } from "../lib/types";
import MemoryTalks from "./MemoryTalks";
import "./memory.css";

const UNDO_MS = 12_000; // as on the brain page
const MAX_IMPORTANCE = 5;
const OWNER = "owner";
const SORTS: Record<FactSort, string> = { newest: "Newest first", importance: "Most important", recalled: "Last recalled" };
const PROBLEMS: Record<string, string> = {
  actions_disabled: "Changes to memories are switched off in the settings.",
  not_found: "This memory has already changed.",
  database_too_old: "The memory's database is too old for this.",
  unreachable: "No answer from Neuro. It may not have been done.",
};

// The page is gone while another one is shown. When it comes back, it begins with what it had, and asks for the new list meanwhile.
let lastSort: FactSort = "newest";
const lastLists = new Map<boolean, FactList>(); // by whether it is that of the forgotten ones

const memories = (value: number) => count(value, "memory", "memories");

export default function MemoryPage({ jump = null }: { jump?: Jump | null }) {
  const { info, api, connected } = useService();
  const toast = useToast();
  const [talks, setTalks] = useState(false); // her notes on conversations, instead of the memories
  const [forgotten, setForgotten] = useState(false);
  const [list, setList] = useState<FactList | null>(() => lastLists.get(false) ?? null);
  const [failed, setFailed] = useState(""); // why the list could not be read
  const [busy, setBusy] = useState<ReadonlySet<string>>(new Set());
  const [undoable, setUndoable] = useState<ReadonlyMap<string, Fact>>(new Map()); // just forgotten, still in the list
  const [held, setHeld] = useState<ReadonlyMap<string, number>>(new Map()); // importance before a change, to sort by
  const [query, setQuery] = useState("");
  const [speaker, setSpeaker] = useState("all");
  const [topic, setTopic] = useState(""); // the key of the one to show, or "" for all
  const [still, setStill] = useState(false); // a topic was chosen: the rows that come with it do not rise
  const [sort, setSort] = useState<FactSort>(lastSort);
  const [sought, setSought] = useState<{ id: string } | null>(null); // the memory to go to; a new object each time
  const [notes, setNotes] = useState<Talk[]>([]); // on conversations, to say that a search finds something there too
  const searched = useDeferredValue(query);
  const picked = useDeferredValue(topic); // the chip answers at once, a long list a little later
  const rows = useRef<HTMLUListElement>(null);
  const search = useRef<HTMLInputElement>(null);
  const requests = useRef(0); // the answers to all but the last one are outdated
  const reached = useRef(sought); // it is not gone to again when the list changes
  const acting = useRef(new Set<string>()); // one action per fact at a time; `busy` shows it

  const load = useCallback(async (from: Api) => {
    const request = ++requests.current;
    try {
      const next = await from.facts("all", forgotten);
      if (request !== requests.current) return;
      lastLists.set(forgotten, next);
      setList((old) => ({ ...next, facts: keepSame(old?.facts ?? [], next.facts) }));
      setFailed("");
      const { sought } = latest.current;
      if (!forgotten && sought && sought !== reached.current && !next.facts.some((fact) => fact.node_id === sought.id)) {
        setSought(null);
        toast("This memory is not there any more.", { bad: true });
      }
    } catch (error) {
      if (request !== requests.current) return;
      setFailed(readProblem(error, { database_unreadable: "The memory's database is locked or damaged." }));
    }
  }, [forgotten, toast]);

  useEffect(() => {
    if (!api) return;
    void load(api);
    const onFocus = () => void load(api); // she has learned something in Discord meanwhile
    window.addEventListener("focus", onFocus);
    return () => {
      requests.current++;
      window.removeEventListener("focus", onFocus);
    };
  }, [api, load]);
  useEffect(() => {
    if (api && connected && failed) void load(api);
  }, [connected]); // only when the service is back

  const show = (state: boolean) => {
    setTalks(false);
    if (state === forgotten) return;
    setForgotten(state);
    setList(lastLists.get(state) ?? null);
    setFailed("");
    setUndoable(new Map());
    setHeld(new Map());
  };
  useEffect(() => {
    if (!jump) return;
    const id = memoryOf(jump.target);
    setSought(id === null ? null : { id });
    if (jump.target === "talks") setTalks(true);
    else if (jump.target === "forgotten") show(true);
    else if (id !== null) {
      show(false);
      showAll();
      if (api && list && !forgotten && !list.facts.some((fact) => fact.node_id === id)) void load(api); // learned since
    }
  }, [jump?.seq]);

  const act = async (action: FactAction, fact: Fact) => {
    const id = fact.node_id;
    if (!api || acting.current.has(id)) return;
    acting.current.add(id);
    setBusy(new Set(acting.current));
    try {
      await api.factAction(action, id);
      lastLists.delete(!forgotten); // it goes from one to the other
      if (latest.current.forgotten !== forgotten) return; // the other list is open now
      const row = rowOf(rows.current, id);
      const focused = row?.contains(document.activeElement);
      const neighbour = (row?.nextElementSibling ?? row?.previousElementSibling)?.getAttribute("data-id");
      // What is certain is shown at once; `load` then gets the rest.
      flushSync(() => {
        if (action === "boost" || action === "pin") setHeld((old) => (old.has(id) ? old : new Map(old).set(id, fact.importance)));
        if (action === "pin") setFacts((facts) => facts.map((one) => (one.node_id === id ? { ...one, pinned: true } : one)));
        if (action === "forget") setUndoable((old) => new Map(old).set(id, fact));
        if (action === "restore") {
          setFacts((facts) => [...facts.filter((one) => one.node_id !== id), ...(forgotten ? [] : [fact])]);
          drop(id);
        }
      });
      if (focused) { // the button that was used is gone, unless it was Boost
        const next = action === "restore" && forgotten ? rowOf(rows.current, neighbour) : rowOf(rows.current, id);
        const target = action === "pin" ? ".pinned" : "button";
        if (action !== "boost") (next?.querySelector<HTMLElement>(target) ?? search.current)?.focus({ preventScroll: true });
      }
      if (action === "boost") toast("Boosted.");
      if (action === "restore") toast("Remembered again.");
    } catch (error) {
      const code = error instanceof ApiError ? error.code : "";
      toast(PROBLEMS[code] ?? "Not done. Try again in a moment.", { bad: true });
    } finally {
      acting.current.delete(id);
      setBusy(new Set(acting.current));
      if (latest.current.api) void latest.current.load(latest.current.api);
    }
  };
  const setFacts = (change: (facts: Fact[]) => Fact[]) => setList((old) => old && { ...old, facts: change(old.facts) });
  const drop = useCallback((id: string) => setUndoable((old) => new Map([...old].filter(([other]) => other !== id))), []);

  // For what goes on after an answer. The rows get functions that stay the same, so that only those that changed are drawn again.
  const latest = useRef({ api, forgotten, load, act, sought });
  latest.current = { api, forgotten, load, act, sought };
  const actOn = useCallback((action: FactAction, fact: Fact) => void latest.current.act(action, fact), []);

  const remembered = useMemo(() => (list?.facts ?? []).filter((fact) => !undoable.has(fact.node_id)), [list, undoable]);
  const speakers = useMemo(() => bySpeaker(remembered, [...undoable.values()], list?.speakers ?? []), [remembered, undoable, list]);
  const chosen = speakers.some(({ id }) => id === speaker) ? speaker : "all"; // the last fact of a guest may be gone
  const topics = useMemo(() => countTopics(remembered, [...undoable.values()]), [remembered, undoable]);
  const offered = (key: string) => topics.length > 1 && topics.some((one) => one.key === key);
  if (list && topic && !offered(topic)) setTopic(""); // gone after a refresh. It must not come back by itself with a later memory
  const about = offered(picked) ? picked : "";
  const shown = useMemo(() => {
    const wanted = [...remembered, ...undoable.values()].filter((fact) => chosen === "all" || fact.speaker_id === chosen);
    return sortFacts(searchFacts(withTopic(wanted, about), searched), sort, held);
  }, [remembered, undoable, chosen, about, searched, sort, held]);
  useEffect(() => { // the list may come later, or be drawn anew first, without what it was filtered by
    const row = sought && sought !== reached.current && rowOf(rows.current, sought.id);
    if (!row) return;
    reached.current = sought;
    row.scrollIntoView({ block: "center" });
    row.focus({ preventScroll: true });
  }, [sought, shown]);

  const searching = !!searched.trim();
  useEffect(() => {
    if (!api || !searching || talks) return;
    let current = true;
    api.talks().then(({ episodes }) => current && setNotes(episodes), () => current && setNotes([])); // the list itself says why
    return () => {
      current = false;
    };
  }, [api, searching, talks]);
  const talkHits = useMemo(() => (searching ? searchTalks(notes, searched).length : 0), [notes, searching, searched]);
  /** The other list, if the search finds something there. */
  const also = (found: string, open: () => void) => (
    <> · <button className="also" onClick={() => { open(); search.current?.focus(); }}>Also in {found}</button></>
  );

  const total = remembered.length;
  const hits = shown.filter((fact) => !undoable.has(fact.node_id)).length;
  const now = Date.now();
  const entering = useEntering(!!list);

  const header = (
    <header>
      <h1>Memory</h1>
      <div className="choice" role="group" aria-label="Which memories">
        <button aria-pressed={!talks && !forgotten} onClick={() => show(false)}>Remembered</button>
        <button aria-pressed={!talks && forgotten} onClick={() => show(true)}>Forgotten</button>
        <button aria-pressed={talks} onClick={() => setTalks(true)}>Conversations</button>
      </div>
    </header>
  );
  const showAll = () => {
    setQuery("");
    setSpeaker("all");
    setTopic("");
  };
  const clear = () => {
    showAll();
    search.current?.focus();
  };
  const choose = (key: string) => {
    setTopic(key === topic ? "" : key);
    setStill(true);
  };
  const tools = (
    <div className="tools">
      <input ref={search} className="input" type="search" aria-label={talks ? "Search conversations" : "Search memories"}
        placeholder={talks ? "Search her notes" : "Search text and topics"}
        value={query} onChange={(event) => setQuery(event.target.value)} />
      {!talks && speakers.some(({ id }) => id !== OWNER) && (
        <select className="input" aria-label="Whose memories" value={chosen} onChange={(event) => setSpeaker(event.target.value)}>
          <option value="all">Everybody</option>
          {speakers.map(({ id, name, facts }) => <option key={id} value={id}>{name} ({number(facts)})</option>)}
        </select>
      )}
      {!talks && (
        <select className="input" aria-label="Sort by" value={sort}
          onChange={(event) => { setSort(lastSort = event.target.value as FactSort); setHeld(new Map()); }}>
          {Object.entries(SORTS).map(([value, label]) => <option key={value} value={value}>{label}</option>)}
        </select>
      )}
    </div>
  );
  if (talks) { // the search field is the same one, and keeps the focus
    return (
      <div className="page memory">
        {header}
        {tools}
        <div className="tab-enter" style={{ display: "flex", flex: 1, flexDirection: "column", minHeight: 0 }}>
          <MemoryTalks key="talks" query={searched} onClear={clear}
            also={searching && !forgotten && hits > 0 && also(memories(hits), () => show(false))} />
        </div>
      </div>
    );
  }
  return (
    <div className="page memory">
      {header}
      {tools}

      {topics.length > 1 && (
        <div className="topics" role="group" aria-label="Topics">
          <button aria-pressed={!topic} onClick={() => choose("")}>All</button>
          {commonTopics(topics, topic).map(({ key, name, facts }) => (
            <button key={key} aria-pressed={key === topic} title={`${name}: ${memories(facts)}`} style={{ "--hue": hueOf(key) } as CSSProperties}
              onClick={() => choose(key)}><span>{name}</span> <small>{number(facts)}</small></button>
          ))}
        </div>
      )}
      {list && (
        <p className="count" role="status">
          {searching || about || chosen !== "all" ? `${number(hits)} of ${memories(total)}` : memories(total)}
          {talkHits > 0 && also(count(talkHits, "conversation"), () => setTalks(true))}
          {!list.actions_enabled && " · Changes are off: “Remember things” or “Allow changes” is switched off in Settings."}
        </p>
      )}
      {list && (!api || failed) && (
        <p className="notice bad" role="status">
          <span>{api ? failed : "Neuro's service is not running."} This list may be old.</span>
          {api && <button className="btn small" onClick={() => void load(api)}>Try again</button>}
        </p>
      )}

      <div className="scroll tab-enter" key={`${forgotten ? "forgotten" : "active"}-${topic}`}>
        {shown.length > 0 ? (
          <ul ref={rows} className={still ? "" : entering} aria-label={forgotten ? "Forgotten memories" : "Memories"}>
            {shown.map((fact) => (
              <Row key={fact.node_id} fact={fact} sought={fact.node_id === sought?.id} now={Math.floor(now / 60_000) * 60_000}
                guest={fact.speaker_id === OWNER ? null : speakers.find(({ id }) => id === fact.speaker_id)?.name ?? "Guest"}
                state={undoable.has(fact.node_id) ? "undo" : forgotten ? "forgotten" : "active"}
                actions={list?.actions_enabled ?? false} idle={!!api && !busy.has(fact.node_id)} onAct={actOn} onExpire={drop} />
            ))}
          </ul>
        ) : (
          !list && api && !failed ? <Loading rows={6} /> : <div className="empty"><Nothing {...{ info, api, list, failed, forgotten, query, chosen }}
            onRetry={() => api && void load(api)} onClear={clear} /></div>
        )}
      </div>
    </div>
  );
}

function Nothing({ info, api, list, failed, forgotten, query, chosen, onRetry, onClear }: {
  info: ReturnType<typeof useService>["info"]; api: Api | null; list: FactList | null; failed: string; forgotten: boolean;
  query: string; chosen: string; onRetry: () => void; onClear: () => void;
}) {
  if (list?.facts.length && (query.trim() || chosen !== "all")) {
    return <><p>Nothing found{query.trim() && ` for “${shorten(query)}”`}.</p><button className="btn" onClick={onClear}>Show all</button></>;
  }
  if (list) {
    return forgotten
      ? <><h2>Nothing is forgotten</h2><p>What you forget goes here, and you can bring it back.</p></>
      : <><h2>No memories yet</h2><p>Neuro picks things up while you talk.</p></>;
  }
  if (!api && info?.state === "down") return <><p>Neuro's service is not running.</p>{info.problem && <p>{info.problem}</p>}</>;
  if (failed) return <><p>{failed}</p><button className="btn" onClick={onRetry}>Try again</button></>;
  return <p role="status">Waiting for Neuro's service…</p>;
}

interface RowProps {
  fact: Fact;
  /** It was chosen in the search of the app, and takes the focus. */
  sought: boolean;
  now: number;
  /** Whose fact it is, or null for the owner. */
  guest: string | null;
  state: "active" | "forgotten" | "undo";
  actions: boolean;
  idle: boolean;
  onAct: (action: FactAction, fact: Fact) => void;
  onExpire: (id: string) => void;
}

const Row = memo(function Row({ fact, sought, now, guest, state, actions, idle, onAct, onExpire }: RowProps) {
  const row = useRef<HTMLLIElement>(null);
  const id = fact.node_id;
  useEffect(() => {
    if (state !== "undo") return;
    let timer = 0;
    const wait = (ms: number) => {
      timer = window.setTimeout(() => {
        const inUse = row.current?.matches(":hover, :has(:focus-visible)"); // somebody is about to use it
        if (inUse) wait(1000);
        else fadeOut(row.current, () => onExpire(id));
      }, ms);
    };
    wait(UNDO_MS);
    return () => window.clearTimeout(timer);
  }, [state, id, onExpire]);

  // Its words and buttons changed places. Not for a whole list that comes: only for a row that was there.
  const before = useRef(state);
  useLayoutEffect(() => {
    if (before.current !== state && row.current) fadeIn(row.current);
    before.current = state;
  }, [state]);

  const learned = parseTime(fact.created_at);
  const recalled = parseTime(fact.last_retrieved);
  const action = (name: FactAction, label: string, off?: string, className = "btn plain") => (
    <button className={className} aria-label={`${label}: ${shorten(fact.content)}`} title={off} aria-disabled={!idle || !!off}
      onClick={() => idle && !off && onAct(name, fact)}>{label}</button>
  );

  return (
    <li ref={row} data-id={id} tabIndex={sought ? -1 : undefined} data-state={state} data-pinned={fact.pinned || undefined}>
      <p className="content">{fact.content}</p>
      {state === "undo" ? (
        <p className="facts">Forgotten.</p>
      ) : (
        <p className="facts">
          <span className="worth">Importance {number(fact.importance)}<i aria-hidden="true" style={{ "--worth": Math.min(1, fact.importance / MAX_IMPORTANCE) } as CSSProperties} /></span>
          <span title={learned === null ? undefined : dateTime(learned)}>{learned === null ? "Learned at some time" : `Learned ${ago(learned, now)}`}</span>
          <span title={recalled === null ? undefined : dateTime(recalled)}>
            {fact.retrieve_count === 0 ? "Never recalled" : `Recalled ${count(fact.retrieve_count, "time")}`}
            {recalled !== null && `, last ${ago(recalled, now)}`}
          </span>
          <span className="labels">
            {[guest, ...factLabels(fact)].filter((label) => !!label).map((label) => (
              <span key={label} className="chip" style={{ "--hue": hueOf(label!) } as CSSProperties}>{label} </span>
            ))}
          </span>
        </p>
      )}
      <div className="actions">
        {state === "undo" && action("restore", "Undo", undefined, "btn undo")}
        {state === "active" && (
          <>
            {actions && action("boost", "Boost", fact.importance >= MAX_IMPORTANCE ? "It has the highest importance already" : undefined)}
            {fact.pinned ? <Pinned /> : actions && action("pin", "Pin")}
            {actions && action("forget", "Forget")}
          </>
        )}
        {state === "forgotten" && <>{fact.pinned && <Pinned />}{actions && action("restore", "Restore", undefined, "btn")}</>}
      </div>
    </li>
  );
});

/** Can take the focus: it comes in the place of the button that was used. */
function Pinned() {
  return (
    <span className="pinned" tabIndex={-1}>
      <svg viewBox="0 0 16 16" width="12" height="12" aria-hidden="true">
        <path d="M5 1h6v1.5l-1 .8V7l2.5 2.2V11H8.7L8 15.5 7.3 11H3.5V9.2L6 7V3.3l-1-.8z" fill="currentColor" />
      </svg>
      Pinned
    </span>
  );
}

/** Everybody in the list, the owner first; `gone` do not count. No names of guests are stored: theirs is their Discord id. */
function bySpeaker(facts: Fact[], gone: Fact[], known: FactList["speakers"]) {
  const counts = new Map(gone.map(({ speaker_id }) => [speaker_id, 0]));
  for (const { speaker_id } of facts) counts.set(speaker_id, (counts.get(speaker_id) ?? 0) + 1);
  const named = (id: string) => known.find(({ speaker_id }) => speaker_id === id)?.name ?? id;
  return [...counts]
    .map(([id, facts]) => ({ id, facts, name: id === OWNER ? named(id) : `Guest ${named(id)}` }))
    .sort((a, b) => Number(b.id === OWNER) - Number(a.id === OWNER) || a.name.localeCompare(b.name));
}

const rowOf = (rows: HTMLElement | null, id: string | null | undefined) =>
  id ? rows?.querySelector<HTMLElement>(`[data-id="${CSS.escape(id)}"]`) : null;

/** The new list, with the old objects where nothing changed. */
function keepSame(old: Fact[], next: Fact[]): Fact[] {
  const known = new Map(old.map((fact) => [fact.node_id, fact]));
  return next.map((fact) => {
    const before = known.get(fact.node_id);
    return before && JSON.stringify(before) === JSON.stringify(fact) ? before : fact;
  });
}
