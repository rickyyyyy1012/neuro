/** The settings page without the page: order, search, checks, the draft of unsaved changes, and texts. */
import type {
  KeyName, KeyState, RestartTarget, SettingField, Settings, SettingSection, SettingsPatch, SettingsSaved, SettingValue,
} from "./types";

export const idOf = (section: string, field: string) => `${section}.${field}`;

export type Restarted = Exclude<RestartTarget, "none">;
/** Those that this app can restart. */
export const BUTTONS = ["service", "bot"] as const;
const TARGETS: Restarted[] = [...BUTTONS, "terminal"];

// ------------------------------------------------------------ order and search

/** What is changed most. The other sections follow in the order of the service. "memory.summaries" goes with "memory". */
export const FIRST = [
  "model", "personality", "memory", "tts", "idle", "quota", "backup", "roleplay", "search", "discord",
];

const placeOf = (section: SettingSection) => {
  const place = FIRST.indexOf(section.name.split(".")[0]);
  return place < 0 ? FIRST.length : place;
};
export const isFirst = (section: SettingSection) => placeOf(section) < FIRST.length;

export function ordered(sections: SettingSection[]): SettingSection[] {
  return [...sections].sort((a, b) => placeOf(a) - placeOf(b)); // stable
}

const wordsOf = (query: string) => query.toLowerCase().split(/\s+/).filter(Boolean);

/** Whether every word of the query is somewhere in the texts. */
export function matches(query: string, ...texts: string[]): boolean {
  const text = texts.join("\n").toLowerCase();
  return wordsOf(query).every((word) => text.includes(word));
}

/** The sections with only those fields for which `keep` is true; without the empty ones. */
export function filtered(
  sections: SettingSection[], keep: (field: SettingField, section: SettingSection) => boolean,
): SettingSection[] {
  return sections
    .map((section) => ({ ...section, fields: section.fields.filter((field) => keep(field, section)) }))
    .filter((section) => section.fields.length > 0);
}

export function search(sections: SettingSection[], query: string): SettingSection[] {
  if (!query.trim()) return sections;
  return filtered(sections, (field, section) =>
    matches(query, section.title, idOf(section.name, field.key), field.label, field.help));
}

// ---------------------------------------------------------- values and checks

/** What a control holds: the text as it was typed, or whether a switch is on. */
export type Raw = string | boolean;
export type Parsed = { value: SettingValue; error?: undefined } | { value?: undefined; error: string };

/** Channels are edited in config.toml, also if the service would take them. */
export const editable = (field: SettingField) => !field.read_only && field.type !== "string_map";

export function toRaw(value: SettingValue): Raw {
  if (typeof value === "boolean") return value;
  if (Array.isArray(value)) return value.join("\n");
  return typeof value === "object" ? "" : String(value);
}

/** "Enter a whole number from 1 to 50." */
export function numberRule({ type, min, max }: Pick<SettingField, "type" | "min" | "max">): string {
  const range =
    min !== undefined && max !== undefined ? ` from ${min} to ${max}`
    : min !== undefined ? `, at least ${min}`
    : max !== undefined ? `, at most ${max}`
    : "";
  return `Enter a ${type === "integer" ? "whole number" : "number"}${range}.`;
}

export function parse(field: SettingField, raw: Raw): Parsed {
  if (typeof raw === "boolean") return { value: raw };
  switch (field.type) {
    case "integer":
    case "number": {
      const text = raw.trim();
      const shape = field.type === "integer" ? /^[+-]?\d+$/ : /^[+-]?(\d+\.?\d*|\.\d+)$/;
      const value = Number(text);
      const fits = shape.test(text) && value >= (field.min ?? -Infinity) && value <= (field.max ?? Infinity)
        && (field.type === "number" ? Number.isFinite(value) : Number.isSafeInteger(value));
      if (fits) return { value };
      return { error: numberRule(field) + (field.type === "number" && text.includes(",") ? " Use a point, not a comma." : "") };
    }
    case "string_list":
      return { value: raw.split("\n").map((line) => line.trim()).filter(Boolean) };
    case "string":
      return { value: raw.trim() };
    default:
      return { value: raw };
  }
}

export const same = (a: SettingValue, b: SettingValue) => a === b || JSON.stringify(a) === JSON.stringify(b);

/** A value in a sentence; null if it is too long for one. */
export function shown(value: SettingValue): string | null {
  if (typeof value === "boolean") return value ? "on" : "off";
  if (typeof value === "object") return null;
  if (value === "") return "empty";
  const text = String(value);
  return text.length > 40 || text.includes("\n") ? null : text;
}

// ------------------------------------------------------------------ the draft

/** `base`: the value in the file when the field was first edited. */
export interface Edit {
  raw: Raw;
  base: SettingValue;
}
export type Draft = Readonly<Record<string, Edit>>;

export interface Change {
  id: string;
  section: string;
  field: SettingField;
  parsed: Parsed;
}

/** The edits that differ from the loaded settings, in the order of the page. */
export function changesOf(settings: Settings, draft: Draft): Change[] {
  return ordered(settings.sections).flatMap((section) =>
    section.fields.flatMap((field) => {
      const id = idOf(section.name, field.key);
      if (!(id in draft) || !editable(field)) return [];
      const parsed = parse(field, draft[id].raw);
      return parsed.error === undefined && same(parsed.value, field.value)
        ? []
        : [{ id, section: section.name, field, parsed }];
    }));
}

export function edited(draft: Draft, id: string, raw: Raw, loaded: SettingValue): Draft {
  return { ...draft, [id]: { raw, base: id in draft ? draft[id].base : loaded } };
}

export function without(draft: Draft, id: string): Draft {
  const { [id]: _, ...rest } = draft;
  return rest;
}

/** Only what was changed. Invalid values are the caller's to refuse. */
export function patchOf(changes: Change[]): SettingsPatch {
  const patch: SettingsPatch = {};
  for (const { section, field, parsed } of changes) {
    if (parsed.error === undefined) (patch[section] ??= {})[field.key] = parsed.value;
  }
  return patch;
}

/**
 * The draft after the settings were loaded again. An edit that was taken back, or that is in the file by now, goes: else it
 * would turn into a change once the file changes. The others stay, whatever is in the file.
 */
export function rebased(draft: Draft, settings: Settings): Draft {
  const fields = new Map(
    settings.sections.flatMap((section) => section.fields.map((field) => [idOf(section.name, field.key), field])),
  );
  return Object.fromEntries(
    Object.entries(draft).filter(([id, { raw, base }]) => {
      const field = fields.get(id);
      if (!field || !editable(field)) return false;
      const { value } = parse(field, raw);
      return value === undefined || !(same(value, base) || same(value, field.value));
    }),
  );
}

/** The settings with the patch in them, until the service was asked again. */
export function patched(settings: Settings, patch: SettingsPatch): Settings {
  return {
    ...settings,
    sections: settings.sections.map((section) => ({
      ...section,
      fields: section.fields.map((field) => {
        const value = patch[section.name]?.[field.key];
        return value === undefined ? field : { ...field, value };
      }),
    })),
  };
}

/** The draft after `sent` was saved: what was typed since then stays. */
export function afterSave(draft: Draft, sent: Draft, patch: SettingsPatch): Draft {
  const saved = new Map(
    Object.entries(patch).flatMap(([section, values]) =>
      Object.entries(values).map(([key, value]) => [idOf(section, key), value] as const)),
  );
  return Object.fromEntries(
    Object.entries(draft).flatMap(([id, edit]) => {
      const base = saved.get(id);
      if (base === undefined) return [[id, edit]];
      return edit.raw === sent[id]?.raw ? [] : [[id, { raw: edit.raw, base }]];
    }),
  );
}

// ---------------------------------------------------------------------- texts

const escaped = (text: string) => text.replace(/[.*+?^${}()|[\]\\]/g, "\\$&");
const mentions = (message: string, name: string) =>
  new RegExp(`(?<![\\w.])${escaped(name)}(?![\\w]|\\.\\w)`, "i").test(message);

/** Which field a message of the service is about, if it names one: "section.field", or the key or label of one that was sent. */
export function fieldIn(message: string, settings: Settings, patch: SettingsPatch): string | null {
  const all = settings.sections.flatMap((section) =>
    section.fields.map((field) => ({ id: idOf(section.name, field.key), field, sent: field.key in (patch[section.name] ?? {}) })));
  const sent = all.filter((entry) => entry.sent);
  const found =
    sent.find(({ id }) => mentions(message, id)) ??
    all.find(({ id }) => mentions(message, id)) ??
    only(sent.filter(({ field }) => mentions(message, field.key))) ??
    only(sent.filter(({ field }) => mentions(message, field.label)));
  return found?.id ?? null;
}

const only = <T>(found: T[]): T | undefined => (found.length === 1 ? found[0] : undefined);

const find = (id: string, sections: SettingSection[]) => {
  for (const section of sections) {
    const field = section.fields.find(({ key }) => idOf(section.name, key) === id);
    if (field) return { title: section.title, label: field.label };
  }
  return null;
};

/** The message with the labels from the page instead of the names from the file. */
export function readable(message: string, sections: SettingSection[]): string {
  return message.replace(/\w+(?:\.\w+)+/g, (id) => {
    const found = find(id, sections);
    return found ? `"${found.label}"` : id;
  });
}

/** "Daily brief: Time": what a field is called away from its section. */
export function nameOf(id: string, sections: SettingSection[]): string {
  const found = find(id, sections);
  if (!found) return id;
  return found.label === found.title ? found.label : `${found.title}: ${found.label}`;
}

/** Who has to be started again, and the names of the settings that wait for it. */
export type Restarts = Partial<Record<Restarted, string[]>>;

export function restartsOf(saved: Pick<SettingsSaved, "restart_targets">, sections: SettingSection[]): Restarts {
  return merged({}, Object.fromEntries(
    TARGETS.map((target) => [target, (saved.restart_targets[target] ?? []).map((id) => nameOf(id, sections))]),
  ));
}

export function merged(old: Restarts, added: Restarts): Restarts {
  return Object.fromEntries(
    TARGETS.map((target) => [target, [...new Set([...(old[target] ?? []), ...(added[target] ?? [])])]] as const)
      .filter(([, names]) => names.length > 0),
  );
}

/** "Voice, Theme and 3 more" */
export function listed(names: string[], most = 3): string {
  // "and 1 more" would be no shorter than the name
  return names.length <= most + 1 ? names.join(", ") : `${names.slice(0, most).join(", ")} and ${names.length - most} more`;
}

export function savedText(restarts: Restarts): string {
  const parts = BUTTONS.flatMap((target) => (restarts[target] ? [`${target} (${listed(restarts[target])})`] : []));
  return "Saved."
    + (parts.length ? ` Restart required: ${parts.join(", ")}.` : "")
    + (restarts.terminal ? " A terminal chat that is open still has the old values." : "");
}

/** "restart service, bot"; "" if the running service uses a change at once. */
export function restartLabel(field: Pick<SettingField, "restart">): string {
  const targets = TARGETS.filter((target) => field.restart.includes(target));
  return targets.length ? `restart ${targets.join(", ")}` : "";
}

// ----------------------------------------------------------------------- keys

interface KeyInfo {
  label: string;
  help: string;
  /** Who reads the key once and keeps it. The others look it up for each request. */
  restart: Restarted | null;
}

const KEYS: Record<KeyName, KeyInfo> = {
  gemini: { label: "Gemini key", help: "For the model. A new one counts after a restart of the service.", restart: "service" },
  fish: { label: "Fish Audio key", help: "For her voice. A new one counts at once.", restart: null },
  langsearch: { label: "LangSearch key", help: "For searching the web. A new one counts at once.", restart: null },
  discord: { label: "Discord bot token", help: "For the bot. A new one counts after a restart of the bot.", restart: "bot" },
};
export const keyInfo = (name: string): KeyInfo => KEYS[name as KeyName] ?? { label: name, help: "", restart: null };

export function keyStateText({ stored, source }: KeyState): string {
  if (!stored) return "Not stored";
  return source === "environment" ? "From an environment variable, which wins over a stored key" : "Stored";
}

export function keySavedText(name: string, state: KeyState): string {
  const { label, restart } = keyInfo(name);
  if (state.source === "environment") return `${label}: stored. The environment variable still wins over it.`;
  return restart ? `${label}: stored. Restart required: ${restart}.` : `${label}: stored.`;
}

// ---------------------------------------------------------------------- store

/** What outlives the page, which is gone while another one is shown. Never a key. */
interface Kept {
  settings: Settings | null;
  draft: Draft;
  restarts: Restarts;
}

let kept: Kept = { settings: null, draft: {}, restarts: {} };
const listeners = new Set<() => void>();

export const store = {
  get: () => kept,
  set(change: (old: Kept) => Partial<Kept>) {
    kept = { ...kept, ...change(kept) };
    for (const listener of [...listeners]) listener();
  },
  subscribe(listener: () => void) {
    listeners.add(listener);
    return () => void listeners.delete(listener);
  },
};
