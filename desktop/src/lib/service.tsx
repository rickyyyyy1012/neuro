/** The connection to the companion service, for the whole app: where it is, its WebSocket, and what comes in there. */
import { createContext, type ReactNode, use, useCallback, useEffect, useMemo, useRef, useState } from "react";

import { type Api, createApi, serviceUrl } from "./api";
import { onServiceChange, type ServiceInfo, serviceInfo } from "./native";
import type { Mood, ServiceEvent } from "./types";

const RETRY_MS = 1500;

type Listener = (event: ServiceEvent) => void;

interface Service {
  info: ServiceInfo | null;
  /** null while the service is not up. A new one after each restart of the service, so it can be an effect's dependency. */
  api: Api | null;
  /** Whether the WebSocket is open: messages can be sent. */
  connected: boolean;
  /** Whether the service that runs is from before this app, and lacks what it needs. */
  outdated: boolean;
  /** Hers, as last heard. null before that. */
  mood: Partial<Mood> | null;
  /** false if it could not be sent. The answer comes as an event with the same `request_id`. */
  sendChat: (message: { text: string; chat_id: string | null; request_id: string }) => boolean;
  /** Every event of the service. Returns how to stop. */
  subscribe: (listener: Listener) => () => void;
}

const ServiceContext = createContext<Service | null>(null);

export function useService(): Service {
  const service = use(ServiceContext);
  if (!service) throw new Error("useService outside of ServiceProvider");
  return service;
}

export function ServiceProvider({ children }: { children: ReactNode }) {
  const [info, setInfo] = useState<ServiceInfo | null>(null);
  const [connected, setConnected] = useState(false);
  const [attempt, setAttempt] = useState(0); // counts up when the socket is lost
  const [outdated, setOutdated] = useState(false);
  const [mood, setMood] = useState<Partial<Mood> | null>(null);
  const hearMood = useCallback(({ energy, mischief }: Partial<Mood> = {}) => {
    if (energy === undefined && mischief === undefined) return;
    setMood((old) => (old?.energy === energy && old?.mischief === mischief ? old : { energy, mischief }));
  }, []);
  const socket = useRef<WebSocket | null>(null);
  const listeners = useRef(new Set<Listener>());

  useEffect(() => {
    let current = true;
    const refresh = () =>
      serviceInfo().then(
        (next) => current && setInfo((old) => (old && JSON.stringify(old) === JSON.stringify(next) ? old : next)),
        () => {}, // Rust always answers
      );
    void refresh();
    const stop = onServiceChange(() => void refresh());
    return () => {
      current = false;
      stop();
    };
  }, [attempt]);

  const { state, host, port, token } = info ?? { state: "starting", host: "", port: 0, token: "" };
  const api = useMemo(
    () => (state === "up" ? createApi({ host, port, token } as ServiceInfo) : null),
    [state, host, port, token],
  );

  useEffect(() => {
    setOutdated(false);
    if (!api) return;
    let current = true;
    api.status().then((status) => {
      if (!current) return;
      setOutdated(!status.service_up);
      hearMood(status.mood);
    }, () => {});
    return () => {
      current = false;
    };
  }, [api, hearMood]);

  useEffect(() => {
    if (state !== "up") return;
    const url = `${serviceUrl({ host, port } as ServiceInfo, "ws")}/ws?client=terminal&token=${encodeURIComponent(token)}`;
    const ws = new WebSocket(url);
    let retry = 0;
    socket.current = ws;
    ws.onopen = () => setConnected(true);
    ws.onmessage = ({ data }) => {
      let event: ServiceEvent;
      try {
        event = JSON.parse(String(data));
      } catch {
        return;
      }
      if (event.type === "reply" || event.type === "proactive") hearMood(event.mood);
      for (const listener of [...listeners.current]) listener(event);
    };
    ws.onclose = () => {
      setConnected(false);
      retry = window.setTimeout(() => setAttempt((n) => n + 1), RETRY_MS);
    };
    return () => {
      window.clearTimeout(retry);
      ws.onclose = null;
      ws.onmessage = null;
      ws.close();
      setConnected(false);
      if (socket.current === ws) socket.current = null;
    };
  }, [state, host, port, token, attempt, hearMood]);

  const sendChat = useCallback<Service["sendChat"]>((message) => {
    const ws = socket.current;
    if (ws?.readyState !== WebSocket.OPEN) return false;
    ws.send(JSON.stringify({ type: "chat", ...message, source: "terminal" }));
    return true;
  }, []);

  const subscribe = useCallback<Service["subscribe"]>((listener) => {
    listeners.current.add(listener);
    return () => void listeners.current.delete(listener);
  }, []);

  const service = useMemo(
    () => ({ info, api, connected, outdated, mood, sendChat, subscribe }),
    [info, api, connected, outdated, mood, sendChat, subscribe],
  );
  return <ServiceContext value={service}>{children}</ServiceContext>;
}
