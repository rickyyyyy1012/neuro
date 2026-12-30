/** Everything in config.toml that the service offers, and the keys. What a field is comes from the service (`GET /settings`). */
import {
  type CSSProperties, type KeyboardEvent, memo, type ReactNode, type SubmitEvent, useCallback, useEffect, useMemo, useRef, useState,
  useSyncExternalStore,
} from "react";

import type { Api } from "../lib/api";
import { Loading } from "../lib/loading";
import { useEntering } from "../lib/motion";
import type { Jump } from "../lib/palette";
import { restart } from "../lib/restart";
import { useService } from "../lib/service";
import {
  afterSave, BUTTONS, type Change, changesOf, type Draft, type Edit, editable, edited, fieldIn, filtered, idOf, isFirst, keyInfo,
  keySavedText, keyStateText, listed, matches, merged, ordered, patched, patchOf, type Raw, readable, rebased, type Restarted,
  restartLabel, type Restarts, restartsOf, same, savedText, search, shown, store, toRaw, without,
} from "../lib/settings";
import { useToast } from "../lib/toast";
import type { KeyName, KeyState, SettingField, SettingValue } from "../lib/types";
import "./settings.css";

const KEYS = "keys"; // the name of the keys' own section; no section of config.toml is called that
const controlId = (id: string) => `setting-${id}`;
const headingId = (section: string) => `settings-${section}`;
const textOf = (problem: unknown) => (problem instanceof Error ? problem.message : String(problem));

let latest = 0; // counts the requests for the settings: only the answer of the last one is used
let served: Api | null = null; // the service that this page last talked to

export default function SettingsPage({ jump = null }: { jump?: Jump | null }) {
  const { info, api } = useService();
  const toast = useToast();
  const { settings, draft, restarts } = useSyncExternalStore(store.subscribe, store.get);
  const [problem, setProblem] = useState<string | null>(null); // the settings could not be loaded
  const [refused, setRefused] = useState<{ id: string | null; text: string } | null>(null);
  const [saving, setSaving] = useState(false);
  const [query, setQuery] = useState("");
  const [onlyChanged, setOnlyChanged] = useState(false);
  const [discarded, setDiscarded] = useState<Draft | null>(null);
  const [target, setTarget] = useState<string | null>(null); // the control to go to
  const heading = useRef<HTMLHeadingElement>(null);

  const load = useCallback(async () => {
    if (!api) return;
    const turn = ++latest;
    try {
      const loaded = await api.settings();
      if (turn !== latest) return;
      store.set((old) => ({ settings: loaded, draft: rebased(old.draft, loaded) }));
      setProblem(null);
    } catch (error) {
      if (turn === latest) setProblem(textOf(error));
    }
  }, [api]);

  useEffect(() => {
    void load();
    const onFocus = () => void load(); // the terminal's settings write the same file
    window.addEventListener("focus", onFocus);
    return () => {
      latest++;
      window.removeEventListener("focus", onFocus);
    };
  }, [load]);

  const changes = useMemo(() => (settings ? changesOf(settings, draft) : []), [settings, draft]);
  const invalid = changes.find(({ parsed }) => parsed.error !== undefined);

  // Save, Discard and the like go away when they are used, and the focus would go with them.
  useEffect(() => {
    if (document.activeElement === document.body) heading.current?.focus({ preventScroll: true });
  }, [changes.length === 0, discarded, restarts]);

  const show = (id: string) => {
    if (!document.getElementById(controlId(id))) { // filtered out
      setQuery("");
      setOnlyChanged(false);
    }
    setTarget(id);
  };
  useEffect(() => {
    if (!target) return;
    const control = document.getElementById(controlId(target));
    control?.scrollIntoView({ block: "center" });
    control?.focus({ preventScroll: true });
    setTarget(null);
  }, [target]);
  useEffect(() => {
    if (!jump) return;
    show(jump.target);
  }, [jump?.seq]);

  const edit = useCallback((id: string, raw: Raw, loaded: SettingValue) => {
    store.set((old) => ({ draft: edited(old.draft, id, raw, loaded) }));
    setRefused(null); // also about another field: it can be this one that puts it right
    setDiscarded(null);
  }, []);
  const undo = useCallback((id: string) => {
    store.set((old) => ({ draft: without(old.draft, id) }));
    setRefused(null);
    document.getElementById(controlId(id))?.focus(); // the button that was pressed is gone
  }, []);

  const discard = () => {
    setDiscarded(draft);
    setRefused(null);
    setOnlyChanged(false);
    store.set(() => ({ draft: {} }));
  };
  const takeBack = () => {
    store.set((old) => ({ draft: { ...discarded, ...old.draft } }));
    setDiscarded(null);
  };

  const save = async () => {
    if (!settings?.writable || !api || saving || changes.length === 0) return;
    if (invalid) {
      show(invalid.id);
      return;
    }
    const patch = patchOf(changes);
    setSaving(true);
    setRefused(null);
    try {
      const saved = await api.saveSettings(patch);
      const added = restartsOf(saved, settings.sections);
      store.set((old) => ({
        settings: old.settings && patched(old.settings, patch),
        draft: afterSave(old.draft, draft, patch),
        restarts: merged(old.restarts, added),
      }));
      setOnlyChanged(false);
      toast(savedText(added));
      void load();
    } catch (error) {
      const text = textOf(error);
      const id = fieldIn(text, settings, patch);
      const here = id !== null && id in draft;
      const shownText = readable(text, settings.sections);
      if (!heading.current) toast(`Settings not saved. ${shownText}`, { bad: true }); // the page was left meanwhile
      setRefused({ id: here ? id : null, text: shownText });
      if (here) show(id);
    } finally {
      setSaving(false);
    }
  };

  useSaveKey(save);
  // Here and not with the sections: those go while a search finds nothing, and would come in again after it.
  const opening = useEntering(!!settings) !== "";

  if (!settings) {
    return (
      <div className="page settings">
        <header><h1>Settings</h1></header>
        {!api ? <p className="empty">{downText(info?.state, info?.problem)}</p>
          : problem ? (
            <div className="empty" role="alert">
              <p>{problem}</p>
              <button className="btn" onClick={() => void load()}>Try again</button>
            </div>
          ) : <Loading rows={6} />}
      </div>
    );
  }

  const all = ordered(settings.sections);
  const found = search(all, query);
  const visible = onlyChanged ? filtered(found, (field, section) => idOf(section.name, field.key) in draft) : found;
  const keys = (Object.entries(settings.keys) as [KeyName, KeyState][])
    .filter(([name]) => !onlyChanged && matches(query, "Keys", name, keyInfo(name).label, keyInfo(name).help));
  const changedSections = new Set(changes.map(({ section }) => section));
  const count = changes.length;

  const groups: Group[] = visible.map((section) => ({
    name: section.name,
    title: section.title,
    changed: changedSections.has(section.name),
    content: section.fields.map((field) => {
      const id = idOf(section.name, field.key);
      return (
        <FieldRow
          key={field.key} id={id} field={field} edit={draft[id]} change={changes.find((change) => change.id === id)}
          refused={refused?.id === id ? refused.text : null} locked={!settings.writable} onEdit={edit} onUndo={undo}
        />
      );
    }),
  }));
  const rest = groups[visible.filter(isFirst).length]; // where the less important ones begin
  if (rest) rest.apart = true;
  if (keys.length > 0) {
    groups.splice(visible.filter(isFirst).length, 0, {
      name: KEYS, title: "Keys", changed: false,
      content: keys.map(([name, state]) => <KeyRow key={name} name={name} state={state} api={api} locked={!settings.writable} />),
    });
  }

  return (
    <div className="page settings">
      <header>
        <h1 ref={heading} tabIndex={-1}>Settings</h1>
        <input
          className="input" type="search" placeholder="Search" aria-label="Search the settings" value={query}
          onChange={(event) => setQuery(event.target.value)}
        />
        <div className="spacer" />
        {count === 0 && discarded && (
          <p className="quiet" role="status">
            Discarded. <button className="link" onClick={takeBack}>Undo</button>
          </p>
        )}
        {(count > 0 || onlyChanged) && (
          <div className="savebar">
            <button className="link" onClick={() => setOnlyChanged(!onlyChanged)}>
              {onlyChanged ? "Show all" : `${count} unsaved ${count === 1 ? "change" : "changes"}`}
            </button>
            <button className="btn plain" onClick={discard} disabled={saving}>Discard</button>
            <button
              className="btn primary" onClick={() => void save()} disabled={saving || !api || !settings.writable || count === 0}
              title="Ctrl+S"
            >
              {saving ? "Saving…" : "Save"}
            </button>
          </div>
        )}
      </header>

      {!api && <p className="notice"><span>{downText(info?.state, info?.problem)} Changes can be saved when it is back.</span></p>}
      {api && problem && <p className="notice bad" role="alert"><span>{problem}</span></p>}
      {!settings.writable && (
        <p className="notice"><span>These settings are read-only: the service was started without a config file to write to.</span></p>
      )}
      {refused && !refused.id && <p className="notice bad" role="alert"><span>Not saved. {refused.text}</span></p>}
      <RestartNote restarts={restarts} />

      {groups.length > 0 ? <Sections groups={groups} opening={opening} view={onlyChanged ? `changed ${query}` : query.trim()} />
        : <p className="empty">{onlyChanged ? "No unsaved changes." : "No setting matches."}</p>}
    </div>
  );
}

const downText = (state: string | undefined, problem: string | null | undefined) =>
  state === "down" ? (problem ?? "Neuro's service is not running.") : "Neuro's service is starting.";

/** Ctrl+S, wherever the focus is on the page. */
function useSaveKey(save: () => Promise<void>) {
  const current = useRef(save);
  useEffect(() => {
    current.current = save;
  });
  useEffect(() => {
    const onKey = (event: globalThis.KeyboardEvent) => {
      if (!event.ctrlKey || event.altKey || event.shiftKey || event.key.toLowerCase() !== "s") return;
      event.preventDefault(); // else the browser saves the page
      void current.current();
    };
    window.addEventListener("keydown", onKey);
    return () => window.removeEventListener("keydown", onKey);
  }, []);
}

// -------------------------------------------------------------------- sections

interface Group {
  name: string;
  title: string;
  changed: boolean;
  /** With a gap above it in the list. */
  apart?: boolean;
  content: ReactNode;
}

/** All sections below each other, and the list of them, which follows the scrolling. `view`: what is searched for, "" for all. `opening`: they come in. */
function Sections({ groups, opening, view }: { groups: Group[]; opening: boolean; view: string }) {
  const room = useRef<HTMLDivElement>(null);
  const list = useRef<HTMLElement>(null);
  const [current, setCurrent] = useState(groups[0].name);
  const here = groups.some(({ name }) => name === current) ? current : groups[0].name;

  useEffect(() => {
    room.current!.scrollTop = 0;
  }, [view]);
  useEffect(() => {
    list.current!.querySelector("[aria-current]")?.scrollIntoView({ block: "nearest" });
  }, [here]);

  const follow = () => {
    const top = room.current!.getBoundingClientRect().top + 24;
    const passed = [...room.current!.querySelectorAll<HTMLElement>("section")]
      .filter((section) => section.getBoundingClientRect().top <= top);
    setCurrent(passed.at(-1)?.dataset.name ?? groups[0].name);
  };
  const go = (name: string) => {
    const heading = document.getElementById(headingId(name))!;
    heading.closest("section")!.scrollIntoView();
    heading.focus({ preventScroll: true }); // Tab goes on into the section
  };
  // One stop for Tab; the arrows go through the list.
  const move = (event: KeyboardEvent<HTMLElement>) => {
    const buttons = [...event.currentTarget.querySelectorAll("button")];
    const at = buttons.indexOf(document.activeElement as HTMLButtonElement);
    const to = { ArrowDown: at + 1, ArrowUp: at - 1, Home: 0, End: buttons.length - 1 }[event.key];
    if (to === undefined) return;
    event.preventDefault();
    buttons[Math.min(Math.max(to, 0), buttons.length - 1)].focus();
  };

  return (
    <div className="body">
      <nav aria-label="Sections" ref={list} onKeyDown={move}>
        {groups.map(({ name, title, changed, apart }) => (
          <button
            key={name} className={apart ? "apart" : undefined} onClick={() => go(name)}
            tabIndex={name === here ? 0 : -1} aria-current={name === here ? "true" : undefined}
          >
            {title}
            {changed && <span className="dot"><span className="visually-hidden">, unsaved changes</span></span>}
          </button>
        ))}
      </nav>
      <div className={view ? "sections" : "sections whole"} ref={room} onScroll={follow}>
        {groups.map(({ name, title, content }, place) => (
          <section
            key={name} className={opening ? "rise" : undefined} style={{ "--i": place } as CSSProperties} data-name={name}
            aria-labelledby={headingId(name)}
          >
            <h2 id={headingId(name)} tabIndex={-1}>{title}</h2>
            <div className="panel">{content}</div>
          </section>
        ))}
      </div>
    </div>
  );
}

// ---------------------------------------------------------------------- fields

interface FieldRowProps {
  id: string;
  field: SettingField;
  edit: Edit | undefined;
  change: Change | undefined;
  /** What the service said about the value. */
  refused: string | null;
  /** Nothing can be saved. */
  locked: boolean;
  onEdit: (id: string, raw: Raw, loaded: SettingValue) => void;
  onUndo: (id: string) => void;
}

export const FieldRow = memo(function FieldRow({ id, field, edit, change, refused, locked, onEdit, onUndo }: FieldRowProps) {
  const fixed = locked || !editable(field);
  const error = change?.parsed.error ?? refused;
  const tag = !fixed ? restartLabel(field) : locked ? "" : "read-only";
  const wide = field.type === "text" || field.type === "string_list" || field.type === "string_map";
  const [label, help, trouble] = [`${controlId(id)}-label`, `${controlId(id)}-help`, `${controlId(id)}-error`];
  const old = shown(field.value);

  return (
    <div className={wide ? "field wide" : "field"}>
      <div className="about">
        <p className="label" title={id}>
          {fixed ? <span id={label}>{field.label}</span> : <label id={label} htmlFor={controlId(id)}>{field.label}</label>}
          {tag && <span className="tag">{tag}</span>}
        </p>
        <p className="help" id={help}>
          {field.help}
          {field.type === "string_list" && " One per line."}
          {field.type === "string_map" && !field.help.includes("config.toml") && " Edited in config.toml."}
        </p>
      </div>
      <div className="control">
        {fixed ? <FixedValue id={controlId(id)} field={field} label={label} /> : (
          <Control
            field={field} raw={edit ? edit.raw : toRaw(field.value)} onRaw={(raw) => onEdit(id, raw, field.value)}
            attributes={{
              id: controlId(id),
              "aria-describedby": error ? `${help} ${trouble}` : help,
              "aria-invalid": error ? true : undefined,
            }}
          />
        )}
        {error && <p className="error" id={trouble} role="alert">{error}</p>}
        {change && !fixed && (
          <p className="was">
            {edit && !same(edit.base, field.value)
              ? (old ? `Changed elsewhere meanwhile, to ${old}.` : "Also changed elsewhere meanwhile.")
              : (old ? `Was ${old}.` : "Changed.")}{" "}
            <button className="link" onClick={() => onUndo(id)} aria-label={`Undo the change of ${field.label}`}>Undo</button>
          </p>
        )}
      </div>
    </div>
  );
});

interface ControlProps {
  field: SettingField;
  raw: Raw;
  onRaw: (raw: Raw) => void;
  attributes: { id: string; "aria-describedby": string; "aria-invalid": true | undefined };
}

function Control({ field, raw, onRaw, attributes }: ControlProps) {
  const text = String(raw);
  switch (field.type) {
    case "boolean":
      return (
        <input
          {...attributes} className="switch" type="checkbox" role="switch" checked={raw === true}
          onChange={(event) => onRaw(event.target.checked)}
        />
      );
    case "enum": {
      const options = field.options ?? [];
      return (
        <select {...attributes} className="input" value={text} onChange={(event) => onRaw(event.target.value)}>
          {/* The file can hold something else. */}
          {(options.includes(text) ? options : [text, ...options]).map((option) => (
            <option key={option} value={option}>{option || "(empty)"}</option>
          ))}
        </select>
      );
    }
    case "text":
    case "string_list":
      return (
        <textarea
          {...attributes} className="input" rows={3} spellCheck={false} value={text}
          onChange={(event) => onRaw(event.target.value)}
        />
      );
    default:
      // Numbers too: a number input gives "" for what is not one yet.
      return (
        <input
          {...attributes} className="input" type="text" autoComplete="off" spellCheck={false} value={text}
          inputMode={field.type === "integer" ? "numeric" : field.type === "number" ? "decimal" : undefined}
          onChange={(event) => onRaw(event.target.value)}
        />
      );
  }
}

/** Nothing to change, but the search goes to it like to any other. */
function FixedValue({ id, field: { value }, label }: { id: string; field: SettingField; label: string }) {
  const place = { id, tabIndex: -1 };
  if (typeof value === "object") {
    const rows = Array.isArray(value) ? value.map((entry) => [entry]) : Object.entries(value);
    if (rows.length === 0) return <p {...place} className="fixed quiet">None</p>;
    return (
      <table {...place} aria-labelledby={label}>
        <tbody>{rows.map((cells, row) => <tr key={row}>{cells.map((cell, at) => <td key={at}>{cell}</td>)}</tr>)}</tbody>
      </table>
    );
  }
  const text = typeof value === "boolean" ? (value ? "On" : "Off") : String(value);
  return <p {...place} className={text ? "fixed" : "fixed quiet"}>{text || "Empty"}</p>;
}

// -------------------------------------------------------------------- restarts

/** What waits for a restart that the app can do, until then or until it was put away. */
function RestartNote({ restarts }: { restarts: Restarts }) {
  const { api } = useService();
  const toast = useToast();
  const [busy, setBusy] = useState(false);
  const waiting = BUTTONS.filter((target) => restarts[target]);
  const done = (...targets: Restarted[]) =>
    store.set(({ restarts: old }) => ({
      restarts: Object.fromEntries(Object.entries(old).filter(([target]) => !targets.includes(target as Restarted))),
    }));

  // Another api object: the service was restarted, and has read the file.
  useEffect(() => {
    if (!api || api === served) return;
    if (served) done("service");
    served = api;
  }, [api]);

  if (waiting.length === 0) return null;

  const start = async (target: "service" | "bot") => {
    setBusy(true);
    try {
      await restart(target);
    } catch (error) {
      toast(textOf(error), { bad: true });
    } finally {
      setBusy(false);
    }
  };
  return (
    <div className="notice" role="status">
      <p>Restart required: {waiting.map((target) => `${target} (${listed(restarts[target]!)})`).join(", ")}.</p>
      {waiting.map((target) => (
        <button key={target} className="btn small" disabled={busy} onClick={() => void start(target)}>Restart {target}</button>
      ))}
      <button className="btn plain small" onClick={() => done(...waiting)}>Dismiss</button>
    </div>
  );
}

// ------------------------------------------------------------------------ keys

/** The value is only ever in the input itself: not in a state, not in the draft. */
function KeyRow({ name, state, api, locked }: { name: KeyName; state: KeyState; api: Api | null; locked: boolean }) {
  const toast = useToast();
  const [open, setOpen] = useState(false);
  const [busy, setBusy] = useState(false);
  const [problem, setProblem] = useState<string | null>(null);
  const input = useRef<HTMLInputElement>(null);
  const button = useRef<HTMLButtonElement>(null);
  const { label, help, restart } = keyInfo(name);
  const id = controlId(idOf(KEYS, name));

  const close = () => {
    setProblem(null);
    setOpen(false);
  };
  useEffect(() => {
    const element = input.current;
    if (!open || !element) return;
    element.focus();
    return () => { // saved, cancelled, or the page is left
      element.value = "";
      button.current?.focus();
    };
  }, [open]);

  const send = async (event: SubmitEvent) => {
    event.preventDefault();
    const element = input.current!;
    const value = element.value.trim();
    element.value = "";
    if (!value || !api) {
      setProblem(value ? "Neuro's service is not running." : "Paste the key first.");
      element.focus();
      return;
    }
    setBusy(true);
    try {
      const { stored, source } = await api.storeKey(name, value);
      store.set((old) => ({
        settings: old.settings && { ...old.settings, keys: { ...old.settings.keys, [name]: { stored, source } } },
        restarts: restart && source !== "environment" ? merged(old.restarts, { [restart]: [label] }) : old.restarts,
      }));
      toast(keySavedText(name, { stored, source }));
      close();
    } catch (error) {
      setProblem(textOf(error));
      element.focus();
    } finally {
      setBusy(false);
    }
  };

  return (
    <div className="field">
      <div className="about">
        <p className="label" id={`${id}-label`}>{label}</p>
        <p className="help">{help}</p>
      </div>
      <div className="control">
        <p className={state.stored ? "fixed" : "fixed quiet"}>{keyStateText(state)}</p>
        {open ? (
          <form className="key" onSubmit={(event) => void send(event)} onKeyDown={(event) => event.key === "Escape" && close()}>
            <input
              ref={input} id={id} className="input" type="password" autoComplete="off" spellCheck={false}
              aria-label={`New key: ${label}`} aria-invalid={problem ? true : undefined} aria-describedby={`${id}-error`}
            />
            <button className="btn" disabled={busy || !api}>Save</button>
            <button className="btn plain" type="button" onClick={close}>Cancel</button>
            <p className="error" id={`${id}-error`} role="alert">{problem}</p>
          </form>
        ) : (
          <button
            ref={button} className="btn" onClick={() => setOpen(true)} disabled={locked || !api}
            aria-describedby={`${id}-label`}
          >
            Set key
          </button>
        )}
      </div>
    </div>
  );
}
