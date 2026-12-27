import { type CSSProperties, type ReactNode, useCallback, useEffect, useId, useLayoutEffect, useRef, useState } from "react";

import { useCountUp } from "../lib/countup";
import {
  ago, clock, count, dateTime, droppedLines, duration, modelRows, number, parseTime, percent, quotaNote, share, timeOfDay,
} from "../lib/format";
import { Loading } from "../lib/loading";
import { type LogName, logTail, type ServiceInfo } from "../lib/native";
import { inWords, nextReset } from "../lib/quota";
import { restart } from "../lib/restart";
import { useService } from "../lib/service";
import { useToast } from "../lib/toast";
import type { Status } from "../lib/types";
import "./status.css";

const REFRESH_MS = 5000;
const LOG_LINES = 200;
const LINE_PX = 18; // as in status.css
const LOGS: Record<LogName, string> = { service: "service.log", bot: "discord_bot.log" };

let last: { status: Status; at: number } | null = null; // to begin with, when the page is opened again
const lastLogs = new Map<LogName, string[]>();

export default function StatusPage() {
  const { info, api } = useService();
  const [status, setStatus] = useState(last?.status ?? null);
  const [updated, setUpdated] = useState(last?.at ?? 0);
  const [failed, setFailed] = useState(false);

  const load = useCallback(async (signal: AbortSignal) => {
    if (!api) return;
    try {
      const next = await api.status();
      if (signal.aborted) return;
      last = { status: next, at: Date.now() };
      setStatus(next);
      setUpdated(last.at);
      setFailed(false);
    } catch {
      if (!signal.aborted) setFailed(true);
    }
  }, [api]);
  usePolling(load);

  const answers = !!api && !failed;
  const old = status !== null && !answers;
  const starting = info === null || info.state === "starting";
  return (
    <div className="page status">
      <header>
        <h1>Status</h1>
        <span className="spacer" />
        {status && !old && <span className="quiet">Updated {clock(updated)}</span>}
      </header>
      {!answers && (
        <div className={starting ? "notice" : "notice bad"} role="status">
          <div>
            <strong>{starting ? "Neuro's service is starting." : api ? "Neuro's service does not answer." : "Neuro's service is not running."}</strong>
            {info?.problem && ` ${info.problem}`}
            {old && <p>The values below are old, from {clock(updated)}.</p>}
          </div>
        </div>
      )}
      {answers && info?.problem && <div className="notice bad" role="status"><p>{info.problem}</p></div>}
      <div className="tiles" data-old={old || undefined}>
        <ServiceTile {...{ info, status, answers, starting }} />
        <BotTile {...{ info, status, answers }} />
        {status && <Tiles status={status} old={old} />}
      </div>
      <Log />
    </div>
  );
}

/** Calls `task` now, then every few seconds while the window can be seen, never twice at the same time. */
function usePolling(task: (signal: AbortSignal) => Promise<void>) {
  useEffect(() => {
    const stop = new AbortController();
    let timer = 0;
    let running = false;
    const run = async () => {
      window.clearTimeout(timer);
      if (running || document.hidden) return;
      running = true;
      await task(stop.signal);
      running = false;
      if (!stop.signal.aborted) timer = window.setTimeout(run, REFRESH_MS);
    };
    void run();
    document.addEventListener("visibilitychange", run, { signal: stop.signal });
    return () => {
      stop.abort();
      window.clearTimeout(timer);
    };
  }, [task]);
}

// ------------------------------------------------------------------- tiles

/** `place`: its turn when the tiles come in. They stay mounted, so a refresh does not bring them in again. */
function Tile({ title, place, wide, children }: { title: string; place: number; wide?: boolean; children: ReactNode }) {
  const id = useId();
  return (
    <section className={wide ? "card rise wide" : "card rise"} style={{ "--i": place } as CSSProperties} aria-labelledby={id}>
      <h2 id={id}>{title}</h2>
      {children}
    </section>
  );
}

function ServiceTile({ info, status, answers, starting }: {
  info: ServiceInfo | null; status: Status | null; answers: boolean; starting: boolean;
}) {
  const since = parseTime(status?.service_started_at);
  return (
    <Tile title="Service" place={0}>
      <State live={answers && !!status}>
        {starting ? "Starting…" : answers ? (status ? "Running" : "Connecting…") : info?.state === "up" ? "Not answering" : "Not running"}
      </State>
      {answers && status && (
        <p>{since !== null && <span title={dateTime(since)}>Up {duration(Date.now() - since)} · </span>}version {status.version}</p>
      )}
      <Restart
        name="service" mine={info?.service_started_by_app ?? false} running={info?.state !== "down"} busy={starting} ready
      />
    </Tile>
  );
}

function BotTile({ info, status, answers }: { info: ServiceInfo | null; status: Status | null; answers: boolean }) {
  const connected = answers && !!status?.bot_connected;
  return (
    <Tile title="Discord bot" place={1}>
      <State live={connected}>{connected ? "Connected" : "Not connected"}</State>
      {!connected && info?.bot_running && <p>{answers ? "It runs, but the service does not hear from it." : "It runs, and waits for the service."}</p>}
      {connected && (
        <p>{status.bot_in_voice ? (status.voice_muted ? "In a voice call, muted" : "In a voice call") : "Not in a voice call"}</p>
      )}
      <Restart
        name="bot" mine={info?.bot_started_by_app ?? false} running={connected || !!info?.bot_running} ready={answers}
      />
    </Tile>
  );
}

const State = ({ live, children }: { live: boolean; children: ReactNode }) => (
  <p className="value state" data-live={live || undefined}>{children}</p>
);

/** The app only stops what it has started. What does not run, e.g. after a crash, can be started if it is `ready` for that. */
function Restart({ name, mine, running, busy, ready }: {
  name: "service" | "bot"; mine: boolean; running: boolean; busy?: boolean; ready: boolean;
}) {
  const toast = useToast();
  const note = useId();
  const [pending, setPending] = useState(false);
  const working = pending || !!busy;
  const verb = mine || running ? "Restart" : "Start";
  const allowed = pending || mine || (!running && ready);
  const click = async () => {
    if (working) return;
    setPending(true);
    try {
      await restart(name);
    } catch (error) { // Rust's text for the user
      toast(typeof error === "string" ? error : `The ${name} could not be started.`, { bad: true });
    } finally {
      setPending(false);
    }
  };
  return (
    <div className="restart">
      {/* While it works it stays enabled, or it would lose the keyboard focus. */}
      <button className="btn" disabled={!allowed} aria-disabled={working} aria-describedby={allowed ? undefined : note} onClick={() => void click()}>
        {pending ? `${verb}ing…` : busy && mine ? "Starting…" : `${verb} ${name}`}
      </button>
      {!allowed && <span id={note}>{busy ? "Starting" : running ? "Not started by this app" : "Needs the service"}</span>}
    </div>
  );
}

function Tiles({ status, old }: { status: Status; old: boolean }) {
  const { memory, mood, active_chat: chat, backup } = status;
  const now = Date.now();
  const tidied = parseTime(status.consolidation_last);
  const backedUp = parseTime(backup?.last_at);
  return (
    <>
      <Tile title="Mood" place={2}>
        <div className="dials">
          <Dial label="Energy" value={mood.energy} />
          <Dial label="Mischief" value={mood.mischief} />
        </div>
      </Tile>
      <Tile title="Requests today" place={3} wide>
        <Today used={status.requests_today} limit={status.requests_limit} old={old} />
        <ul>
          {modelRows(status).map(({ name, used, now: answering }) => (
            <li key={name}><Meter label={name} value={used} limit={status.model_limit} live={answering} /></li>
          ))}
        </ul>
      </Tile>
      <Tile title="Model" place={4}>
        <p className="value name">{status.model}</p>
        <p>Thinking level: {status.thinking_level.toLowerCase() || "default"}</p>
      </Tile>
      <Tile title="Active chat" place={5}>
        <p className="value name">{chat.title}</p>
        <p>{chat.chat_id === null && "Not started yet · "}{count(status.chats_count, "chat")} in all</p>
      </Tile>
      <Tile title="Memory" place={6}>
        <p className="value">{memory ? <Counted value={memory.facts_total} show={(total) => count(total, "memory", "memories")} /> : "Off"}</p>
        <p>{memory ? `${number(memory.facts_owner)} about you, ${number(memory.facts_guest)} about guests` : "Switched off, or not readable now"}</p>
      </Tile>
      <Tile title="Nightly tidy-up" place={7}>
        <p className="value">{tidied === null ? "Not yet" : ago(tidied, now)}</p>
        {tidied !== null && <p>{dateTime(tidied)}</p>}
      </Tile>
      {backup && (
        <Tile title="Last backup" place={8}>
          <p className="value">{backedUp === null ? "None yet" : ago(backedUp, now)}</p>
          {backup.error ? <p className="trouble">Something is wrong: {backup.error}</p> : backedUp !== null && <p>{dateTime(backedUp)}</p>}
        </Tile>
      )}
    </>
  );
}

/** All models together, and when the count starts again. */
function Today({ used, limit, old }: { used: number; limit: number; old: boolean }) {
  const now = new Date();
  const reset = nextReset(now);
  return (
    <div className="today">
      <Arc line={CLOSED} box="0 0 80 80" filled={share(used, limit)} short={!!quotaNote(used, limit)} />
      <Meter label="All models" value={used} limit={limit} big />
      {/* The page is not drawn again while the service is away, so the time left would soon be wrong. */}
      <p>Starts again {!old && `${inWords(reset.getTime() - now.getTime())}, `}at {timeOfDay(reset.getTime())}</p>
    </div>
  );
}

// ------------------------------------------------------------------ meters

/** A part of its own, so that only the number is drawn again while it counts up. */
function Counted({ value, show }: { value: number; show: (value: number) => string }) {
  return show(useCountUp(value));
}

function Meter({ label, value, limit, live, big }: { label: string; value: number; limit: number; live?: boolean; big?: boolean }) {
  const note = quotaNote(value, limit);
  const text = `${number(value)} of ${number(limit)}`;
  return (
    <div className={big ? "meter big" : "meter"} data-live={live || undefined} data-short={!!note || undefined}>
      <span className="label">{label}{live && <em>answers now</em>}</span>
      <span className="figure">{note && <em>{note}</em>}{big ? <><b><Counted value={value} show={number} /></b> of {number(limit)}</> : text}</span>
      <div className="track" role="meter" aria-label={label} aria-valuemin={0} aria-valuemax={limit} aria-valuenow={Math.min(value, limit)}
        aria-valuetext={note ? `${text}, ${note}` : text}>
        <div style={{ "--share": share(value, limit) } as CSSProperties} />
      </div>
    </div>
  );
}

const OPEN = "M 17.4 62.6 A 32 32 0 1 1 62.6 62.6"; // three quarters of a circle, open at the bottom
const CLOSED = "M 40 8 a 32 32 0 0 1 0 64 a 32 32 0 0 1 0 -64"; // all of it, from the top

/** Only to look at: what it shows is said by the meter around it or next to it. */
function Arc({ line, box, filled, short }: { line: string; box: string; filled: number; short?: boolean }) {
  const gradient = useId();
  return (
    <svg className="arc" viewBox={box} data-short={short || undefined} aria-hidden="true">
      <defs>
        <linearGradient id={gradient} x1="0" y1="1" x2="1" y2="0"><stop offset="0" /><stop offset="1" /></linearGradient>
      </defs>
      <path className="rest" d={line} pathLength={100} />
      {/* An attribute, so that the style sheet can take the colour away when the value is old. */}
      <path className="fill" d={line} pathLength={100} stroke={`url(#${gradient})`} style={{ strokeDasharray: `${filled * 100} 200`, opacity: filled > 0 ? 1 : 0 }} />
      {/* Whole numbers, or a full one would jump from 0 to 100%. */}
      <text x="40" y="46"><Counted value={Math.round(filled * 100)} show={(done) => percent(done / 100)} /></text>
    </svg>
  );
}

function Dial({ label, value }: { label: string; value: number }) {
  const filled = share(value, 1);
  return (
    <div className="dial" role="meter" aria-label={label} aria-valuemin={0} aria-valuemax={100} aria-valuenow={Math.round(filled * 100)}
      aria-valuetext={percent(filled)}>
      <Arc line={OPEN} box="0 0 80 72" filled={filled} />
      <span aria-hidden="true">{label}</span>
    </div>
  );
}

// --------------------------------------------------------------------- log

function Log() {
  const [name, setName] = useState<LogName>("service");
  const [log, setLog] = useState<{ name: LogName; lines: string[]; failed: boolean } | null>(null);
  const block = useRef<HTMLPreElement>(null);
  const atEnd = useRef(true); // before the new lines came. Another log has a new block, so it starts at its end.
  const shown = useRef<string[]>([]);

  const load = useCallback(async (signal: AbortSignal) => {
    try {
      const text = await logTail(name, LOG_LINES);
      if (signal.aborted) return;
      const pre = block.current;
      atEnd.current = !pre || pre.scrollHeight - pre.scrollTop - pre.clientHeight < LINE_PX;
      const lines = text ? text.replace(/\n$/, "").split(/\r?\n/) : [];
      lastLogs.set(name, lines);
      setLog({ name, lines, failed: false });
    } catch {
      if (!signal.aborted) setLog((old) => (old?.name === name ? { ...old, failed: true } : { name, lines: [], failed: true }));
    }
  }, [name]);
  usePolling(load);

  const lines = log?.name === name ? log.lines : lastLogs.get(name) ?? null; // not those of the other log
  useLayoutEffect(() => {
    const pre = block.current;
    if (!pre || !lines) return;
    // Somebody who reads further up keeps the lines in view, although older ones have gone at the top.
    if (atEnd.current) pre.scrollTop = pre.scrollHeight;
    else pre.scrollTop -= droppedLines(shown.current, lines) * LINE_PX;
    shown.current = lines;
  }, [lines]);

  return (
    <section className="log rise" style={{ "--i": 9 } as CSSProperties} aria-label="Logs">
      <div className="bar">
        <h2>Log</h2>
        <div className="choice" role="group" aria-label="Which log">
          <button aria-pressed={name === "service"} onClick={() => setName("service")}>Service</button>
          <button aria-pressed={name === "bot"} onClick={() => setName("bot")}>Discord bot</button>
        </div>
        <span className="quiet">
          {LOGS[name]}, the last {LOG_LINES} lines{log?.name === name && log.failed && " · could not be read just now"}
        </span>
      </div>
      {lines && lines.length > 0 ? (
        <pre key={name} className="tab-enter" ref={block} tabIndex={0} role="region" aria-label={LOGS[name]}>{lines.join("\n")}</pre>
      ) : (
        <div className="none">{lines ? <p className="empty">Nothing in this log.</p> : <Loading />}</div>
      )}
    </section>
  );
}
