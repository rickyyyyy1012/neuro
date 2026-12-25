import { useCallback, useDeferredValue, useEffect, useMemo, useRef, useState } from "react";

import { type Api, ApiError } from "../lib/api";
import { ago, count, dateTime, number, parseTime, searchTalks, shorten } from "../lib/format";
import { useService } from "../lib/service";
import { useToast } from "../lib/toast";
import type { Talk, TalkList } from "../lib/types";

const PROBLEMS: Record<string, string> = {
  actions_disabled: "Changes to memories are switched off in the settings.",
  not_ready: "Neuro is still working on this one. Try again in a minute.",
  unreachable: "No answer from Neuro. It may not have been done.",
};
const UNREADABLE: Record<string, string> = {
  memory_off: "“Remember things” is switched off in Settings.",
  database_unreadable: "The memory's database is locked or damaged.",
};

const conversations = (value: number) => count(value, "conversation");

/** Neuro's notes on past conversations. What is forgotten here can be taken back until the list is closed. */
export default function MemoryTalks() {
  const { info, api, connected } = useService();
  const toast = useToast();
  const [list, setList] = useState<TalkList | null>(null);
  const [failed, setFailed] = useState("");
  const [gone, setGone] = useState<ReadonlySet<string>>(new Set());
  const [busy, setBusy] = useState("");
  const [query, setQuery] = useState("");
  const searched = useDeferredValue(query);
  const search = useRef<HTMLInputElement>(null);
  const requests = useRef(0); // the answers to all but the last one are outdated

  const load = useCallback(async (from: Api) => {
    const request = ++requests.current;
    try {
      const next = await from.talks();
      if (request !== requests.current) return;
      setList(next);
      setGone(new Set());
      setFailed("");
    } catch (error) {
      if (request !== requests.current) return;
      setFailed((error instanceof ApiError && UNREADABLE[error.code]) || "Neuro's service does not answer.");
    }
  }, []);
  useEffect(() => {
    if (api) void load(api);
    return () => void requests.current++;
  }, [api, load]);
  useEffect(() => {
    if (api && connected && failed) void load(api);
  }, [connected]); // only when the service is back

  const act = async (talk: Talk) => {
    if (!api || busy) return;
    const forget = !gone.has(talk.id);
    setBusy(talk.id);
    try {
      await api.talkAction(forget ? "forget" : "restore", talk.id);
      setGone((old) => new Set(forget ? [...old, talk.id] : [...old].filter((id) => id !== talk.id)));
      if (!forget) toast("Remembered again.");
    } catch (error) {
      toast(PROBLEMS[error instanceof ApiError ? error.code : ""] ?? "Not done. Try again in a moment.", { bad: true });
    } finally {
      setBusy("");
    }
  };

  const shown = useMemo(() => searchTalks(list?.episodes ?? [], searched), [list, searched]);
  const total = (list?.episodes.length ?? 0) - gone.size;
  const hits = shown.filter(({ id }) => !gone.has(id)).length;
  const now = Date.now();

  return (
    <>
      <div className="tools">
        <input ref={search} className="input" type="search" aria-label="Search conversations" placeholder="Search her notes"
          value={query} onChange={(event) => setQuery(event.target.value)} />
      </div>
      {list && (
        <p className="count" role="status">
          {searched.trim() ? `${number(hits)} of ${conversations(total)}` : conversations(total)}
          {!list.actions_enabled && " · Changes are off: “Allow changes” is switched off in Settings."}
        </p>
      )}
      {list && (!api || failed) && (
        <p className="notice" role="status">
          {api ? failed : "Neuro's service is not running."} This list may be old.
          {api && <button className="btn" onClick={() => void load(api)}>Try again</button>}
        </p>
      )}
      <div className="scroll">
        {shown.length > 0 ? (
          <ul aria-label="Conversations">
            {shown.map((talk) => {
              const start = parseTime(talk.start);
              const forgotten = gone.has(talk.id);
              const label = forgotten ? "Undo" : "Forget";
              return (
                <li key={talk.id} data-state={forgotten ? "undo" : "active"}>
                  <div className="content">{talk.points.map((point) => <p key={point}>{point}</p>)}</div>
                  <p className="facts">
                    {start !== null && <span>{dateTime(start)}</span>}
                    {start !== null && <span>{ago(start, now)}</span>}
                    <span>{forgotten ? "Forgotten." : count(talk.exchanges, "exchange")}</span>
                  </p>
                  <div className="actions">
                    {list?.actions_enabled && (
                      <button className={forgotten ? "btn undo" : "btn plain"} aria-label={`${label}: ${shorten(talk.points[0])}`}
                        aria-disabled={!api || !!busy} onClick={() => void act(talk)}>{label}</button>
                    )}
                  </div>
                </li>
              );
            })}
          </ul>
        ) : (
          <div className="empty">
            {list?.episodes.length ? (
              <>
                <p>Nothing found for “{shorten(query)}”.</p>
                <button className="btn" onClick={() => { setQuery(""); search.current?.focus(); }}>Show all</button>
              </>
            ) : list ? (
              <p>No notes yet. Neuro writes down what you talked about once a conversation has been quiet for a while.</p>
            ) : !api && info?.state === "down" ? (
              <p>Neuro's service is not running.</p>
            ) : failed ? (
              <><p>{failed}</p><button className="btn" onClick={() => api && void load(api)}>Try again</button></>
            ) : (
              <p role="status">{api ? "Loading…" : "Waiting for Neuro's service…"}</p>
            )}
          </div>
        )}
      </div>
    </>
  );
}
