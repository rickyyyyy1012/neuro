/**
 * The Rust side of the app (`src-tauri/`): processes, `memory/service.json`, log files and the webview of the brain page.
 *
 * In a plain browser (`npm run dev` with NEURO_DEV_PORT and VITE_NEURO_DEV_TOKEN set) there is no Rust side. Then the
 * service is reached through Vite's proxy, and what needs Rust does nothing. A build does not contain that part.
 */
import { invoke, isTauri } from "@tauri-apps/api/core";
import { getCurrentWebview } from "@tauri-apps/api/webview";

export interface ServiceInfo {
  /** "starting": the app has started it, or waits for it. "down": it is not there, `problem` may say why. */
  state: "starting" | "up" | "down";
  /** Where it listens; empty unless `state` is "up". Never log the token. */
  host: string;
  port: number;
  token: string;
  /** Whether this app started them. It only ever stops those. */
  service_started_by_app: boolean;
  bot_started_by_app: boolean;
  bot_running: boolean;
  problem: string | null;
}

export type LogName = "service" | "bot";
export interface Bounds {
  x: number;
  y: number;
  width: number;
  height: number;
}

export const native = isTauri();
export const browserDev = import.meta.env.DEV && !native;

export async function serviceInfo(): Promise<ServiceInfo> {
  if (browserDev) {
    return {
      state: "up", host: "127.0.0.1", port: 0, token: import.meta.env.VITE_NEURO_DEV_TOKEN ?? "",
      service_started_by_app: false, bot_started_by_app: false, bot_running: false, problem: null,
    };
  }
  return invoke<ServiceInfo>("service_info");
}

/** Called when the state of the service or the bot changes; ask `serviceInfo` for the new one. Also once at the start. */
export function onServiceChange(callback: () => void): () => void {
  return listen("service-changed", callback, callback); // what changed before it listened was missed
}

/** The tray asks for a page. */
export function onNavigate(callback: (page: string) => void): () => void {
  return listen<string>("navigate", callback);
}

function listen<T>(event: string, callback: (payload: T) => void, onListening?: () => void): () => void {
  if (!native) return () => {};
  const stop = getCurrentWebview().listen<T>(event, ({ payload }) => callback(payload));
  if (onListening) void stop.then(onListening);
  return () => void stop.then((unlisten) => unlisten());
}

/** Both reject with a text for the user, e.g. when the app did not start the process itself. */
export const restartService = () => command("restart_service");
export const restartBot = () => command("restart_bot");

/** The end of `logs/service.log` or `logs/discord_bot.log`; "" if there is none. */
export async function logTail(name: LogName, lines = 200): Promise<string> {
  return native ? invoke<string>("log_tail", { name, lines }) : "";
}

/** The brain page is a webview of its own that lies over ours: it forbids to be framed. Bounds in CSS pixels. */
export const showBrain = (bounds: Bounds) => command("brain_show", { bounds });
export const hideBrain = () => command("brain_hide");

async function command(name: string, args?: Record<string, unknown>): Promise<void> {
  if (native) await invoke(name, args);
}
