/** Requests to the companion service. */
import { fetch as nativeFetch } from "@tauri-apps/plugin-http";

import { browserDev, type ServiceInfo } from "./native";
import type {
  BackupChanges, BackupContents, BackupFile, BackupInfo, BackupSide, ChatInfo, FactAction, FactList, HistoryMessage, KeyName, KeyState, Memories, Settings, SettingsPatch, SettingsSaved, Status, TalkList,
} from "./types";

const TIMEOUT_MS = 15_000;

export class ApiError extends Error {
  /** `code` is the service's own, "unreachable", or "http_<status>"; the message is for the user. */
  constructor(readonly code: string, readonly status: number, message?: string) {
    super(message ?? (code.startsWith("http_") ? `Neuro's service answered with an error (${status}).` : code.replaceAll("_", " ")));
    this.name = "ApiError";
  }
}

/** Why something could not be read, for the user. `known`: what the service's codes mean there. */
export function readProblem(error: unknown, known: Record<string, string> = {}): string {
  if (!(error instanceof ApiError) || error.code === "unreachable") return "Neuro's service does not answer.";
  if (known[error.code]) return known[error.code];
  return error.code === "http_404"
    ? "Neuro was started before she could show this. Restart her service, on the Status page or in the tray."
    : "Neuro's service could not read this. Its log on the Status page may say why.";
}

export function serviceUrl(info: ServiceInfo, scheme: "http" | "ws"): string {
  return browserDev ? `${scheme}://${location.host}/__service` : `${scheme}://${info.host}:${info.port}`;
}

/** One request. The service has no CORS headers, so it goes through Rust; the token is only ever in the header. */
async function request<T>(info: ServiceInfo, method: "GET" | "POST", path: string, body?: unknown): Promise<T> {
  const send = browserDev ? window.fetch.bind(window) : nativeFetch;
  let response: Response;
  let data: unknown;
  try {
    response = await send(serviceUrl(info, "http") + path, {
      method,
      headers: {
        Authorization: `Bearer ${info.token}`,
        ...(body === undefined ? {} : { "Content-Type": "application/json" }),
      },
      body: body === undefined ? undefined : JSON.stringify(body),
      signal: AbortSignal.timeout(TIMEOUT_MS),
    });
    data = await response.json().catch((error) => {
      if (response.ok) throw error; // it broke off
      return null;
    });
  } catch {
    throw new ApiError("unreachable", 0, "Neuro's service does not answer.");
  }
  const failure = data as { error?: unknown; message?: unknown } | null;
  // Some endpoints answer 200 with an error in it.
  if (!response.ok || typeof failure?.error === "string") {
    const code = typeof failure?.error === "string" ? failure.error : `http_${response.status}`;
    throw new ApiError(code, response.status, typeof failure?.message === "string" ? failure.message : undefined);
  }
  return data as T;
}

export function createApi(info: ServiceInfo) {
  const get = <T>(path: string) => request<T>(info, "GET", path);
  const post = <T>(path: string, body: unknown) => request<T>(info, "POST", path, body);
  return {
    status: () => get<Status>("/status"),
    chats: () => get<ChatInfo[]>("/history/list"),
    messages: (chatId: string) => get<HistoryMessage[]>(`/history/${encodeURIComponent(chatId)}/messages`),
    newChat: () => post<{ ok: true; chat_id: string; title: string }>("/history/new", {}),
    deleteChat: (chatId: string) => post<{ ok: true }>("/history/delete", { chat_id: chatId }),
    settings: () => get<Settings>("/settings"),
    saveSettings: (patch: SettingsPatch) => post<SettingsSaved>("/settings", patch),
    storeKey: (name: KeyName, value: string) => post<{ ok: true } & KeyState>("/keys", { name, value }),
    /** `speaker`: "all", "owner", or the id of a guest. `forgotten`: those that can be restored. */
    facts: (speaker: string, forgotten = false) =>
      get<FactList>(`/memory/list?speaker_id=${encodeURIComponent(speaker)}&state=${forgotten ? "forgotten" : "active"}`),
    factAction: (action: FactAction, nodeId: string) => post<{ ok: true }>("/brain/action", { action, node_id: nodeId }),
    /** The brain page shows the memories behind this reply, if it is open or opens within a minute. */
    explain: (reply: string, memories: Memories) => post<{ ok: true }>("/brain/why", { reply, memories }),
    talks: () => get<TalkList>("/memory/episodes"),
    talkAction: (action: "forget" | "restore", id: string) => post<{ ok: true }>("/memory/episodes", { action, id }),
    backups: () => get<{ backups: BackupInfo[] }>("/backups"),
    backup: (name: string) => get<BackupContents>(`/backups/${encodeURIComponent(name)}`),
    backupChanges: (name: string) => get<BackupChanges>(`/backups/${encodeURIComponent(name)}/changes`),
    backupChat: (name: string, chatId: string) =>
      get<{ messages: HistoryMessage[] }>(`/backups/${encodeURIComponent(name)}/chat/${encodeURIComponent(chatId)}`),
    /** `side`: the file in the backup, or the one that Neuro uses now. */
    backupFile: (name: string, path: string, side: BackupSide) =>
      get<BackupFile>(`/backups/${encodeURIComponent(name)}/file?path=${encodeURIComponent(path)}&side=${side}`),
  };
}

export type Api = ReturnType<typeof createApi>;
