/** What the companion service sends and takes. The protocol itself is in the docstring of `core/companion_service.py`. */

export interface ChatInfo {
  chat_id: string;
  title: string;
  updated_at: string;
  message_count: number;
  /** The title is the chat's first message, so nothing finds the chat by it. An older service does not send this: then it is not. */
  auto_title?: boolean;
}

/** The ids of the memories that Neuro had before her when she wrote a reply. `always`: the most important ones, which are there anyway. */
export interface Memories {
  found?: number[];
  always?: number[];
}

export interface HistoryMessage {
  ts: string;
  role: "user" | "assistant";
  content: string;
  /** The roleplay character who said it. */
  as?: string;
  personality?: string;
  /** "True" if a picture came with it. */
  image?: string;
  /** Of a reply that had any. */
  memories?: Memories;
}

export interface Mood {
  energy: number;
  mischief: number;
  updated_at?: string;
}

export interface Status {
  service_up: true;
  service_started_at: string;
  version: string;
  /** The model that answers now. */
  model: string;
  thinking_level: string;
  requests_today: number;
  requests_limit: number;
  /** Today's requests of each model, which has a limit of `model_limit`. */
  requests: Record<string, number>;
  model_limit: number;
  mood: Mood;
  /** null: the memory is off, or cannot be read now. */
  memory: { facts_total: number; facts_owner: number; facts_guest: number } | null;
  consolidation_last: string | null;
  bot_connected: boolean;
  bot_in_voice: boolean;
  voice_muted: boolean;
  /** Where turns without a chat go. `chat_id` is null until that chat exists. */
  active_chat: { chat_id: string | null; title: string };
  chats_count: number;
}

/** What is not always there stands apart: a test compares the names above with what a plain service sends. */
export interface Status {
  /** Not there while backups are switched off. `error`: why the last one failed, or what it is without. */
  backup?: { last_at: string | null; error: string | null };
}

export type KeyName = "gemini" | "fish" | "discord" | "langsearch";

/** `source`: an environment variable wins over the keyring. */
export interface KeyState {
  stored: boolean;
  source: "environment" | "keyring" | null;
}

export type SettingValue = string | number | boolean | string[] | Record<string, string>;
/** Who has to be started again before a change counts. "none": the running service uses it at once. */
export type RestartTarget = "none" | "service" | "bot" | "terminal";

export interface SettingField {
  key: string;
  label: string;
  type: "string" | "text" | "integer" | "number" | "boolean" | "enum" | "string_list" | "string_map";
  /** Discord ids are strings here: they do not fit into a JavaScript number. */
  value: SettingValue;
  help: string;
  restart: RestartTarget[];
  read_only: boolean;
  options?: string[];
  min?: number;
  max?: number;
}

export interface SettingSection {
  name: string;
  title: string;
  fields: SettingField[];
}

export interface Settings {
  sections: SettingSection[];
  keys: Record<KeyName, KeyState>;
  /** "section.field" */
  restart_required: string[];
  hot_reloadable: string[];
  /** false: the service was started without a config file to write to. */
  writable: boolean;
}

export type SettingsPatch = Record<string, Record<string, SettingValue>>;

export interface SettingsSaved {
  ok: true;
  restart_required: string[];
  hot_reloaded: string[];
  /** The changed fields again, by who has to be started again. */
  restart_targets: Partial<Record<Exclude<RestartTarget, "none">, string[]>>;
}

export interface Fact {
  node_id: string;
  content: string;
  speaker_id: string;
  created_at: string | null;
  updated_at: string | null;
  last_retrieved: string | null;
  retrieve_count: number;
  importance: number;
  category: string | null;
  topics: string[];
  pinned: boolean;
}

export interface FactList {
  facts: Fact[];
  speakers: { speaker_id: string; name: string; count: number }[];
  actions_enabled: boolean;
}

export type FactAction = "pin" | "boost" | "forget" | "restore";

/** Neuro's notes on one conversation. */
export interface Talk {
  id: string;
  start: string;
  end: string | null;
  exchanges: number;
  points: string[];
}

export interface TalkList {
  episodes: Talk[];
  actions_enabled: boolean;
}

// ----------------------------------------------------------------- backups

export interface BackupInfo {
  name: string;
  /** "before_restore": what an earlier restore replaced. It can be restored too. */
  kind: "backup" | "before_restore";
  made_at: string | null;
  size: number;
  files: number;
  chats: number;
  /** null: the database cannot be read. */
  memories: number | null;
  /** The databases that were damaged when it was made, so that it is without them. */
  missing?: string[];
}

export interface BackupChat {
  chat_id: string;
  title: string;
  roleplay: boolean;
  message_count: number;
  updated_at: string | null;
}

export interface BackupContents {
  files: { path: string; size: number; modified_at: string }[];
  chats: BackupChat[];
  /** null: the database cannot be read. */
  facts: Fact[] | null;
  speakers: FactList["speakers"];
}

export type BackupSide = "backup" | "now";
export type BackupFile =
  | { kind: "text"; text: string; truncated: boolean }
  | { kind: "database"; tables: { name: string; rows: number }[] }
  | { kind: "binary" };

/** What a restore does with a file. "keep": it stays, although the backup has none. */
export type RestoreAction = "add" | "overwrite" | "remove" | "same" | "keep";

export interface BackupChanges {
  files: { path: string; action: RestoreAction }[];
  /** `lost` and `back`: how many messages would go, and come back. */
  chats: { chat_id: string; title: string; action: RestoreAction; lost: number; back: number }[];
  /** `changed`: how many get an older importance, category or topics. */
  memories: { lost: Fact[]; back: Fact[]; changed: number };
}

// ------------------------------------------------------------ WebSocket events

export type InputSource =
  | "terminal"
  | "screenshot"
  | "proactive"
  | "brief"
  | "discord"
  | "discord-reaction"
  | "discord-voice"
  | "watch";

export interface ReplyEvent {
  type: "reply" | "proactive";
  id: string;
  reply: string;
  mood: Partial<Mood>;
  source: string;
  input_source: InputSource;
  display: "terminal" | "all";
  speak: boolean;
  react?: string;
  memories?: Memories;
  request_id?: string | null;
  /** As the sender wrote it: an id, a title, or null for the active chat. */
  chat_id?: string | null;
  user_text?: string;
  has_image?: boolean;
  merged?: string[];
}

export interface UserMessageEvent {
  type: "user_message";
  text: string;
  source: InputSource;
  chat_id: string | null;
  request_id: string | null;
  has_image: boolean;
  reply_to?: { message_id: string; author_name: string; is_from_bot: boolean; content: string };
  speaker?: { id: string | null; name: string; is_owner: boolean };
}

export interface ErrorEvent {
  type: "error";
  error: string;
  detail?: string;
  request_id?: string;
  merged?: string[];
}

export type ServiceEvent = ReplyEvent | UserMessageEvent | ErrorEvent;
