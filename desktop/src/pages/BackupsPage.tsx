import { type CSSProperties, type ReactNode, useCallback, useDeferredValue, useEffect, useMemo, useState } from "react";

import { type Api, readProblem } from "../lib/api";
import { ACTIONS, byDay, changesNothing, chatChange, fileSize, fileTree, restoreCommand, type TreeNode } from "../lib/backups";
import { ago, count, dateTime, factLabels, number, parseTime, searchFacts, timeOfDay } from "../lib/format";
import { Loading } from "../lib/loading";
import { useService } from "../lib/service";
import { useToast } from "../lib/toast";
import type { BackupChanges, BackupContents, BackupInfo, BackupSide, Fact, RestoreAction } from "../lib/types";
import "./backups.css";

const TABS = { changes: "If you restore it", chats: "Chats", memories: "Memories", files: "Files" } as const;
type Tab = keyof typeof TABS;
const OWNER = "owner";
const PROBLEMS: Record<string, string> = {
  unknown_backup: "This backup is gone. The oldest ones are deleted when a new one is made.",
  unreadable: "This could not be read. It is damaged, or in use right now.",
};

interface Loaded<T> {
  data: T | null;
  failed: string;
  retry: () => void;
}

/** What `read` gets, again when `read` changes. */
function useLoaded<T>(read: ((api: Api) => Promise<T>) | null): Loaded<T> {
  const { api } = useService();
  const [state, setState] = useState<{ read: unknown; data: T | null; failed: string }>({ read: null, data: null, failed: "" });
  const [attempt, setAttempt] = useState(0);
  useEffect(() => {
    if (!api || !read) return;
    let current = true;
    setState((old) => (old.read === read ? { ...old, failed: "" } : { read, data: null, failed: "" }));
    read(api).then(
      (data) => current && setState({ read, data, failed: "" }),
      (error) => current && setState({ read, data: null, failed: readProblem(error, PROBLEMS) }),
    );
    return () => {
      current = false;
    };
  }, [api, read, attempt]);
  const fresh = state.read === read; // else it belongs to what was open before
  return { data: fresh ? state.data : null, failed: fresh ? state.failed : "", retry: () => setAttempt((n) => n + 1) };
}

function Waiting({ of: { failed, retry } }: { of: Loaded<unknown> }) {
  const { api, info } = useService();
  if (failed) return <div className="empty" role="alert"><p>{failed}</p><button className="btn" onClick={retry}>Try again</button></div>;
  if (api) return <Loading />;
  return <div className="empty" role="status">{info?.state === "down" ? "Neuro's service is not running." : "Waiting for Neuro's service…"}</div>;
}

const when = (raw: string | null) => {
  const time = parseTime(raw);
  return time === null ? null : dateTime(time);
};
const nameOf = (backup: BackupInfo) => when(backup.made_at) ?? backup.name;

export default function BackupsPage() {
  const list = useLoaded(useCallback((api: Api) => api.backups(), []));
  const [chosen, setChosen] = useState("");
  const [tab, setTab] = useState<Tab>("changes"); // stays when another backup is chosen, to compare them
  const backups = list.data?.backups;
  const backup = backups?.find(({ name }) => name === chosen) ?? backups?.[0];

  const replaced = backups?.filter(({ kind }) => kind === "before_restore") ?? [];

  return (
    <div className="page backups">
      <header>
        <h1>Backups</h1>
        <span className="spacer" />
        {backups && <button className="btn" onClick={list.retry}>Refresh</button>}
      </header>
      {!backups ? <Waiting of={list} /> : !backup ? (
        <div className="empty"><h2>No backups yet</h2><p>Neuro makes them while she runs, unless “Make backups” is switched off in Settings.</p></div>
      ) : (
        <div className="split">
          <nav className="picker" aria-label="Backups">
            <section>
              {byDay(backups.filter(({ kind }) => kind === "backup"), Date.now()).map((day, place) => (
                <Day key={day.title} {...day} place={place} chosen={backup.name} onChoose={setChosen} />
              ))}
            </section>
            {replaced.length > 0 && (
              <section>
                <h2>Replaced by a restore</h2>
                {replaced.map((one) => <Choice key={one.name} backup={one} title={nameOf(one)} chosen={backup.name} onChoose={setChosen} />)}
              </section>
            )}
          </nav>
          <Backup key={backup.name} backup={backup} tab={tab} onTab={setTab} />
        </div>
      )}
    </div>
  );
}

interface Choosing {
  chosen: string;
  onChoose: (name: string) => void;
}

/** One entry for a day, with all of its backups inside. */
function Day({ title, backups, place, chosen, onChoose }: Choosing & { title: string; backups: BackupInfo[]; place: number }) {
  return (
    <details className="rise" style={{ "--i": place } as CSSProperties} open={backups.some(({ name }) => name === chosen)}>
      <summary><span className="made">{title}</span> <span className="quiet">{count(backups.length, "backup")}</span></summary>
      {backups.map((backup) => {
        const time = parseTime(backup.made_at);
        return <Choice key={backup.name} backup={backup} title={time === null ? backup.name : timeOfDay(time)} {...{ chosen, onChoose }} />;
      })}
    </details>
  );
}

function Choice({ backup, title, chosen, onChoose }: Choosing & { backup: BackupInfo; title: string }) {
  const time = parseTime(backup.made_at);
  return (
    <button aria-current={backup.name === chosen ? "true" : undefined} onClick={() => onChoose(backup.name)}>
      <span className="made">{title}</span>
      <span className="quiet">{time === null ? "" : `${ago(time, Date.now())} · `}{fileSize(backup.size)}{!!backup.missing?.length && " · incomplete"}</span>
    </button>
  );
}

function Backup({ backup, tab, onTab: setTab }: { backup: BackupInfo; tab: Tab; onTab: (tab: Tab) => void }) {
  const { name } = backup;
  const [path, setPath] = useState<string | null>(null);
  const contents = useLoaded(useCallback((api: Api) => api.backup(name), [name]));
  const changes = useLoaded(useCallback((api: Api) => api.backupChanges(name), [name]));
  const openFile = (file: string) => {
    setPath(file);
    setTab("files");
  };
  const found = contents.data;

  return (
    <section className="backup tab-enter" aria-label={`Backup from ${nameOf(backup)}`}>
      <div className="bar">
        <div className="choice" role="group" aria-label="What to show">
          {(Object.keys(TABS) as Tab[]).map((one) => (
            <button key={one} aria-pressed={tab === one} onClick={() => setTab(one)}>{TABS[one]}</button>
          ))}
        </div>
        <p className="quiet">
          {count(backup.chats, "chat")} · {backup.memories === null ? "memories unreadable" : count(backup.memories, "memory", "memories")} · {count(backup.files, "file")}
        </p>
      </div>
      {!!backup.missing?.length && (
        <p className="notice bad"><span>This backup is incomplete: {backup.missing.join(" and ")} could not be read when it was made.</span></p>
      )}
      <div key={tab} className="tab-view tab-enter">
        {tab === "changes" && (changes.data
          ? <Changes name={name} changes={changes.data} onOpen={openFile} onRefresh={changes.retry} /> : <Waiting of={changes} />)}
        {tab === "chats" && (found ? <Chats name={name} chats={found.chats} /> : <Waiting of={contents} />)}
        {tab === "memories" && (found ? <Memories facts={found.facts} speakers={found.speakers} /> : <Waiting of={contents} />)}
        {tab === "files" && (found
          ? <Files name={name} files={found.files} changes={changes.data} path={path} onOpen={setPath} /> : <Waiting of={contents} />)}
      </div>
    </section>
  );
}

// ----------------------------------------------------------------- changes

function Changes({ name, changes, onOpen, onRefresh }: {
  name: string; changes: BackupChanges; onOpen: (path: string) => void; onRefresh: () => void;
}) {
  const toast = useToast();
  const { memories } = changes;
  const chats = changes.chats.filter(({ action }) => action !== "same");
  const files = (action: RestoreAction) => changes.files.filter((file) => file.action === action);
  const same = files("same").length;
  const nothing = changesNothing(changes);
  const command = restoreCommand(name);
  const copy = () => navigator.clipboard.writeText(command).then(() => toast("Copied."), () => toast("Could not copy it.", { bad: true }));

  return (
    <div className="scroll">
      <div className="card how">
        {nothing ? <p>Neuro is exactly as in this backup. Restoring it would change nothing.</p> : (
          <>
            <p>This only shows what would happen. To do it, quit Neuro and run this in her folder:</p>
            <p className="command"><code>{command}</code><button className="btn" onClick={() => void copy()}>Copy</button></p>
            <p className="quiet">What gets replaced is moved to a folder of its own in backups, so you can undo it.</p>
          </>
        )}
        <button className="btn plain" onClick={onRefresh}>Compare again</button>
      </div>
      {!nothing && (
        <>
          <Part title="Memories">
            <FactChanges title="She would forget" action="remove" facts={memories.lost} />
            <FactChanges title="She would remember again" action="add" facts={memories.back} />
            {memories.changed > 0 && <p className="quiet">{count(memories.changed, "memory", "memories")} would get an older importance, category or topics.</p>}
            {!memories.lost.length && !memories.back.length && !memories.changed && <p className="quiet">No memory would change.</p>}
          </Part>
          <Part title="Chats">
            {chats.length ? (
              <ul>{chats.map((chat) => (
                <li key={chat.chat_id}><Mark action={chat.action} /><span className="what">{chat.title}</span><span className="quiet">{chatChange(chat)}</span></li>
              ))}</ul>
            ) : <p className="quiet">No chat would change.</p>}
          </Part>
          <Part title="Files">
            <ul>{(["remove", "overwrite", "add", "keep"] as const).flatMap(files).map((file) => (
              <li key={file.path}><Mark action={file.action} /><button className="link" onClick={() => onOpen(file.path)}>{file.path}</button></li>
            ))}</ul>
            {same > 0 && <p className="quiet">{count(same, "file")} would stay the same. Your settings are never touched.</p>}
          </Part>
        </>
      )}
    </div>
  );
}

function Part({ title, children }: { title: string; children: ReactNode }) {
  return <section className="part"><h2>{title}</h2>{children}</section>;
}

/** Says it in words as well, so that the colour is not the only sign. */
const Mark = ({ action }: { action: RestoreAction }) => <span className="mark" data-action={action}>{ACTIONS[action]}</span>;

function FactChanges({ title, action, facts }: { title: string; action: RestoreAction; facts: Fact[] }) {
  if (!facts.length) return null;
  return (
    <details open={facts.length <= 12}>
      <summary>{title} {count(facts.length, "memory", "memories")}</summary>
      <ul>{facts.map((fact) => <li key={fact.node_id}><Mark action={action} /><span className="what">{fact.content}</span></li>)}</ul>
    </details>
  );
}

// ------------------------------------------------------------------- chats

function Chats({ name, chats }: { name: string; chats: BackupContents["chats"] }) {
  const [chosen, setChosen] = useState(chats[0]?.chat_id ?? "");
  const chat = useLoaded(useMemo(() => (chosen ? (api: Api) => api.backupChat(name, chosen) : null), [name, chosen]));
  if (!chats.length) return <div className="empty"><p>There are no chats in this backup.</p></div>;
  return (
    <div className="two">
      <nav className="names" aria-label="Chats in this backup">
        {chats.map(({ chat_id, title, message_count, roleplay, updated_at }) => (
          <button key={chat_id} aria-current={chat_id === chosen ? "true" : undefined} onClick={() => setChosen(chat_id)}>
            <span>{title}</span>
            <span className="quiet">{[roleplay && "Roleplay", count(message_count, "message"), when(updated_at)].filter(Boolean).join(" · ")}</span>
          </button>
        ))}
      </nav>
      {!chat.data ? <Waiting of={chat} /> : (
        <ol className="messages scroll tab-enter" key={chosen} aria-label="Messages" tabIndex={0}>
          {chat.data.messages.map((message, index) => (
            <li key={index} data-role={message.role}>
              <p className="who"><b>{message.role === "user" ? "You" : message.as ?? "Neuro"}</b> <span className="quiet">{when(message.ts)}</span></p>
              <p className="said">{message.content}</p>
            </li>
          ))}
          {!chat.data.messages.length && <li className="quiet">This chat has no messages.</li>}
        </ol>
      )}
    </div>
  );
}

// ---------------------------------------------------------------- memories

function Memories({ facts, speakers }: { facts: Fact[] | null; speakers: BackupContents["speakers"] }) {
  const [query, setQuery] = useState("");
  const searched = useDeferredValue(query);
  const shown = useMemo(() => searchFacts(facts ?? [], searched), [facts, searched]);
  if (!facts) return <div className="empty" role="alert"><p>The memories in this backup are damaged. The rest can still be read.</p></div>;
  if (!facts.length) return <div className="empty"><p>There are no memories in this backup.</p></div>;
  const guest = (id: string) => (id === OWNER ? null : `Guest ${speakers.find(({ speaker_id }) => speaker_id === id)?.name ?? id}`);
  return (
    <>
      <div className="search">
        <input className="input" type="search" aria-label="Search the memories in this backup" placeholder="Search text and topics"
          value={query} onChange={(event) => setQuery(event.target.value)} />
        <span className="quiet" role="status">{searched.trim() ? `${number(shown.length)} of ${number(facts.length)}` : count(facts.length, "memory", "memories")}</span>
      </div>
      <ul className="scroll facts" aria-label="Memories in this backup">
        {shown.map((fact) => (
          <li key={fact.node_id}>
            <p>{fact.content}</p>
            <p className="quiet">{[when(fact.created_at), `Importance ${number(fact.importance)}`, fact.pinned && "Pinned", guest(fact.speaker_id), ...factLabels(fact)].filter(Boolean).join(" · ")}</p>
          </li>
        ))}
        {!shown.length && <li className="quiet">Nothing found.</li>}
      </ul>
    </>
  );
}

// ------------------------------------------------------------------- files

function Files({ name, files, changes, path, onOpen }: {
  name: string; files: BackupContents["files"]; changes: BackupChanges | null; path: string | null; onOpen: (path: string) => void;
}) {
  const tree = useMemo(() => fileTree(files), [files]);
  const actions = useMemo(() => new Map(changes?.files.map((file) => [file.path, file.action])), [changes]);
  return (
    <div className="two">
      <div className="tree scroll" role="group" aria-label="Files in this backup">
        <p className="folder-name">{name}</p>
        <Branch nodes={tree} actions={actions} path={path} onOpen={onOpen} />
      </div>
      {path === null ? <div className="empty"><p>Choose a file to look into it.</p></div>
        : <Viewer key={path} name={name} path={path} file={files.find((one) => one.path === path)} action={actions.get(path)} />}
    </div>
  );
}

function Branch({ nodes, actions, path, onOpen }: {
  nodes: TreeNode[]; actions: ReadonlyMap<string, RestoreAction>; path: string | null; onOpen: (path: string) => void;
}) {
  return (
    <ul>
      {nodes.map((node) => (
        <li key={node.path}>
          {node.kind === "folder" ? (
            <details open>
              <summary><span className="name">{node.name}</span><span className="quiet">{count(node.files, "file")}, {fileSize(node.size)}</span></summary>
              <Branch {...{ actions, path, onOpen }} nodes={node.children} />
            </details>
          ) : (
            <button aria-current={node.path === path ? "true" : undefined} onClick={() => onOpen(node.path)}>
              <span className="name">{node.name}</span>
              <span className="quiet">{fileSize(node.size)}</span>
            </button>
          )}
        </li>
      ))}
    </ul>
  );
}

function Viewer({ name, path, file, action }: {
  name: string; path: string; file: BackupContents["files"][number] | undefined; action: RestoreAction | undefined;
}) {
  const [side, setSide] = useState<BackupSide>(file ? "backup" : "now");
  const opened = useLoaded(useCallback((api: Api) => api.backupFile(name, path, side), [name, path, side]));
  const both = file !== undefined && (action === "overwrite" || action === "same");
  const data = opened.data;
  return (
    <section className="viewer tab-enter" aria-label={path}>
      <div className="about">
        <h2>{path}</h2>
        {both ? (
          <div className="choice" role="group" aria-label="Which version">
            <button aria-pressed={side === "backup"} onClick={() => setSide("backup")}>In the backup</button>
            <button aria-pressed={side === "now"} onClick={() => setSide("now")}>Now</button>
          </div>
        ) : <span className="quiet">{file ? "Only in the backup" : "Not in the backup, this is the one now"}</span>}
        <p className="quiet">
          {action ? <>If you restore: <Mark action={action} /></> : file && "A restore leaves this file alone."}
          {file && side === "backup" && ` · ${fileSize(file.size)} · changed ${when(file.modified_at) ?? "at some time"}`}
        </p>
      </div>
      {!data ? <Waiting of={opened} />
        : data.kind === "text" ? (
          <pre key={side} className="scroll tab-enter" tabIndex={0}>{data.text || "(empty)"}{data.truncated && "\n\n… The file goes on. Only its beginning is shown."}</pre>
        ) : data.kind === "database" ? (
          <div key={side} className="scroll tab-enter">
            <p>A database. Her memories in it are on the Memories tab, if this is vectors.db.</p>
            <table><thead><tr><th>Table</th><th>Rows</th></tr></thead>
              <tbody>{data.tables.map((table) => <tr key={table.name}><td>{table.name}</td><td>{number(table.rows)}</td></tr>)}</tbody></table>
          </div>
        ) : <div className="empty"><p>This file is not text, so it cannot be shown.</p></div>}
    </section>
  );
}
