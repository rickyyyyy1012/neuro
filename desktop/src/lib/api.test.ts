import { beforeEach, expect, test, vi } from "vitest";

import { ApiError, createApi, readProblem } from "./api";
import type { ServiceInfo } from "./native";

const send = vi.hoisted(() => vi.fn());
vi.mock("@tauri-apps/plugin-http", () => ({ fetch: send }));
vi.mock("./native", () => ({ browserDev: false }));

const api = createApi({ host: "127.0.0.1", port: 5, token: "secret" } as ServiceInfo);
const broken = (status: number) => ({ ok: status < 400, status, json: () => Promise.reject(new Error("the body broke off, token=secret")) });
const failure = (promise: Promise<unknown>) => promise.then(() => null, (error: ApiError) => [error.code, error.status, error.message]);

beforeEach(() => send.mockReset());

test("the token is in the header only", async () => {
  send.mockResolvedValue(Response.json([]));
  await api.messages("a/b");
  const [url, { headers }] = send.mock.calls[0];
  expect(url).toBe("http://127.0.0.1:5/history/a%2Fb/messages");
  expect(headers.Authorization).toBe("Bearer secret");
});

test("deleting a chat sends its id, and says why it was refused", async () => {
  send.mockResolvedValue(Response.json({ ok: true }));
  await api.deleteChat("2026-12-23-1200");
  const [url, { method, body }] = send.mock.calls[0];
  expect([url, method, JSON.parse(body)]).toEqual(["http://127.0.0.1:5/history/delete", "POST", { chat_id: "2026-12-23-1200" }]);
  send.mockResolvedValue(Response.json({ error: "busy", message: "Try again." }, { status: 409 }));
  expect(await failure(api.deleteChat("x"))).toEqual(["busy", 409, "Try again."]);
});

test("an answer that breaks off is an error, not null", async () => {
  send.mockResolvedValue(broken(200));
  expect(await failure(api.chats())).toEqual(["unreachable", 0, "Neuro's service does not answer."]);
});

test("an error without JSON keeps its status", async () => {
  send.mockResolvedValue(broken(404));
  expect(await failure(api.messages("x"))).toEqual(["http_404", 404, "Neuro's service answered with an error (404)."]);
});

test("the service's own errors, also those in a 200", async () => {
  send.mockResolvedValue(Response.json({ error: "database_unreadable" }));
  expect(await failure(api.facts("all"))).toEqual(["database_unreadable", 200, "database unreadable"]);
  send.mockResolvedValue(Response.json({ error: "invalid_settings", message: "tts.model must not be empty" }, { status: 400 }));
  expect(await failure(api.saveSettings({}))).toEqual(["invalid_settings", 400, "tts.model must not be empty"]);
});

test("a service that answers with an error is not said to be silent", () => {
  const known = { memory_off: "Switched off." };
  expect(readProblem(new ApiError("unreachable", 0), known)).toBe("Neuro's service does not answer.");
  expect(readProblem(new ApiError("memory_off", 200), known)).toBe("Switched off.");
  expect(readProblem(new ApiError("http_404", 404), known)).toContain("Restart her service"); // it is from before an update
  expect(readProblem(new ApiError("http_500", 500), known)).toContain("could not read this");
});
