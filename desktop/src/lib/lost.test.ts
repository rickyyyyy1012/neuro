/** What happens to a message that had no answer when the connection, the service or the app ended. */
import { describe, expect, it } from "vitest";

import { type ChatAction, type ChatState, entriesOf, fateOf, initialState, isBeingRead, type Outgoing, reduce, unansweredOf } from "./chat";
import type { ChatInfo, HistoryMessage } from "./types";

const NOW = Date.parse("2026-12-23T14:00:00Z");
const A = "2026-12-23-1200";
const B = "2026-12-23-1100";
const SECOND = 1000;

const chat = (chat_id: string, title: string): ChatInfo => ({ chat_id, title, updated_at: "2026-12-23T12:00:00Z", message_count: 2 });
const listed = (...ids: string[]): ChatAction => ({ type: "listed", chats: ids.map((id) => chat(id, id)) });
const said = (text: string, at: number): HistoryMessage[] => [
  { ts: new Date(at).toISOString(), role: "user", content: text }, { ts: new Date(at).toISOString(), role: "assistant", content: `re: ${text}` },
];
const send = (requestId: string, text: string, at = NOW, chatId: string | null = A): ChatAction => ({ type: "send", requestId, chatId, text, at });
const reply = (request_id: string | null, user_text: string, at: number, merged?: string[]): ChatAction => ({
  type: "event", at,
  event: {
    type: "reply", id: "r", reply: `re: ${user_text}`, mood: {}, source: "chat", input_source: "terminal", display: "terminal", speak: false,
    request_id, chat_id: A, user_text, has_image: false, merged,
  },
});
const failure = (request_id: string, error = "GeminiServerError"): ChatAction => ({ type: "event", at: NOW, event: { type: "error", error, request_id } });
const loaded = (messages: HistoryMessage[], askedAt = NOW + 3600 * SECOND, chatId = A): ChatAction => ({ type: "loaded", chatId, messages, askedAt });
const lost: ChatAction = { type: "disconnected" };
const service = (startedAt: number): ChatAction => ({ type: "status", activeChat: { chat_id: A, title: A }, startedAt });

const run = (state: ChatState, ...actions: ChatAction[]) => actions.reduce(reduce, state);
const start = (...actions: ChatAction[]) => run(initialState({ openId: A }), service(NOW - 3600 * SECOND), listed(A, B), loaded([], NOW - 1), ...actions);
/** What the page has after the app was closed and opened again. */
const restarted = (state: ChatState) =>
  run(initialState({ openId: state.openId ?? undefined, outgoing: JSON.parse(JSON.stringify(state.outgoing)) }), listed(A, B));
const open = (state: ChatState) => state.outgoing.map(({ requestId, state: its }) => `${requestId} ${its}`);
const users = (state: ChatState) => entriesOf(state).filter(({ role }) => role === "user").map(({ text }) => text);

describe("a message that waited when the connection was lost", () => {
  const cut = start(send("1", "one"), lost);
  const fate = (state: ChatState, now: number) => fateOf(state.outgoing[0], state.startedAt, now);

  it("is not said to be kept: a service that stops keeps nothing of a turn that it breaks off", () => {
    const state = run(cut, service(NOW + 5 * SECOND), loaded([]));
    expect(state.outgoing).toMatchObject([{ state: "failed" }]);
    expect(state.outgoing[0].kept).toBeFalsy();
    expect(fate(state, NOW + 10 * SECOND)).toBe("gone"); // so it can be sent again at once
  });

  it("may still be answered if the service is the same one, so it is not sent again at once", () => {
    const state = run(cut, service(NOW - 3600 * SECOND), loaded([]));
    expect(fate(state, NOW + 10 * SECOND)).toBe("coming");
    expect(fate(state, NOW + 119 * SECOND)).toBe("coming"); // a turn has two minutes
    expect(fate(state, NOW + 600 * SECOND)).toBe("unknown"); // it can have failed, and be kept: nobody told this app
    expect(run(state, reply("1", "one", NOW + 20 * SECOND)).outgoing).toEqual([]);
  });

  it("may still be answered as long as nobody knows since when the service runs, in whatever order the answers come", () => {
    const early = run({ ...cut, startedAt: null }, loaded([]));
    expect(fate(early, NOW + 10 * SECOND)).toBe("coming");
    expect(fate(run(early, service(NOW + 5 * SECOND)), NOW + 10 * SECOND)).toBe("gone");
  });

  it("is not sent again while a later one is thought about, which may be read with it", () => {
    const state = run(cut, loaded([]), send("2", "two", NOW + 600 * SECOND));
    expect(isBeingRead(state.outgoing[0], unansweredOf(state))).toBe(true);
  });

  it("is told apart from one that the service said it could not answer", () => {
    expect(fate(start(send("1", "one"), failure("1")), NOW + SECOND)).toBe("kept");
    expect(fate(start(send("1", "one"), failure("1", "busy")), NOW + SECOND)).toBe("gone");
    expect(fate(start(send("1", "one"), { type: "failed", requestId: "1", problem: "x" }), NOW + SECOND)).toBe("gone");
    expect(fate(run(cut, loaded([]), failure("1", "busy")), NOW + SECOND)).toBe("gone");
  });
});

describe("the same words twice", () => {
  const twice = start(send("1", "ok"), send("2", "ok", NOW + 5 * SECOND));
  const one = said("ok", NOW + 30 * SECOND);

  it("are two messages: the answer to the first is not one to the second", () => {
    const state = run(twice, reply("1", "ok", NOW + 30 * SECOND + 50), lost, loaded(one));
    expect(open(state)).toEqual(["2 failed"]);
    expect(users(state)).toEqual(["ok"]);
  });

  it("are so too after a restart of the app, which does not know what was shown", () => {
    const state = run(restarted(run(twice, reply("1", "ok", NOW + 30 * SECOND + 50))), loaded(one));
    expect(open(state)).toEqual(["2 failed"]);
    expect(open(run(state, loaded(one)))).toEqual(["2 failed"]);
  });

  it("are so too if the history had the first before its answer came in", () => {
    const state = run(twice, loaded(one, NOW + 30 * SECOND + 10), reply("1", "ok", NOW + 30 * SECOND + 50), lost, loaded(one));
    expect(open(state)).toEqual(["2 failed"]);
  });

  it("answers one message with each entry if both were lost", () => {
    expect(open(run(twice, lost, loaded(one)))).toEqual(["2 failed"]);
    const both = [...one, ...said("ok", NOW + 40 * SECOND)];
    expect(open(run(twice, lost, loaded(both)))).toEqual([]);
    expect(open(run(twice, reply("1", "ok", NOW + 30 * SECOND + 50), lost, loaded(both)))).toEqual([]);
  });

  it("are both found in the one entry that the service made of them", () => {
    expect(open(run(twice, lost, loaded(said("ok\nok", NOW + 30 * SECOND))))).toEqual([]);
    const three = run(twice, send("3", "ok", NOW + 6 * SECOND), lost, loaded(said("ok\nok", NOW + 30 * SECOND)));
    expect(open(three)).toEqual(["3 failed"]);
  });

  it("goes on with what is left when others are taken out of an entry", () => {
    const state = start(send("1", "b"), send("2", "a\nc"), lost, loaded(said("a\nb\nc", NOW + 30 * SECOND)));
    expect(open(state)).toEqual(["2 failed"]); // nobody said "a, c"
  });

  it("are one if Neuro still had the first: it takes the place of its first try", () => {
    const again = start(send("1", "ok"), failure("1"), send("2", "ok", NOW + 60 * SECOND));
    const [answer, history] = [reply("2", "ok", NOW + 70 * SECOND), loaded(said("ok", NOW + 70 * SECOND - 50))];
    expect(open(run(again, answer, history))).toEqual([]);
    expect(open(run(again, lost, history))).toEqual([]);
  });
});

describe("a message of a new chat that was never made", () => {
  const waits: Outgoing = { requestId: "1", chatId: null, text: "hi", at: NOW, state: "waiting" };

  it("was not sent, so after a restart of the app it can be sent again or discarded", () => {
    for (const state of ["waiting", "lost"] as const) {
      const again = run(initialState({ openId: A, outgoing: [{ ...waits, state }] }), listed(A), { type: "open", chatId: null });
      expect(unansweredOf(again)).toMatchObject([{ requestId: "1", state: "failed", problem: expect.stringContaining("not sent") }]);
      expect(again.outgoing[0].kept).toBeFalsy();
      expect(fateOf(again.outgoing[0], null, NOW + SECOND)).toBe("gone");
    }
  });

  it("does not wait for an answer when the next new chat is made", () => {
    const state = run(
      initialState({ openId: A, outgoing: [waits] }), listed(A), { type: "open", chatId: null }, send("2", "you there?", NOW + SECOND, null),
      { type: "created", chatId: "new", title: "New chat", at: NOW + SECOND },
    );
    expect(open(state)).toEqual(["1 failed", "2 waiting"]);
  });

  it("goes on if only the connection was lost while the chat is made", () => {
    const state = start({ type: "open", chatId: null }, send("1", "hi", NOW, null), lost, { type: "created", chatId: "new", title: "New chat", at: NOW });
    expect(open(state)).toEqual(["1 waiting"]);
  });
});

describe("a lost message whose chat was deleted elsewhere", () => {
  const cut = start(send("1", "one", NOW, B), lost);

  it("can be sent again in the open chat, whichever answer comes first", () => {
    for (const actions of [[listed(A), loaded([])], [loaded([]), listed(A)]]) {
      expect(unansweredOf(run(cut, ...actions))).toMatchObject([{ requestId: "1", state: "failed" }]);
    }
  });

  it("can be sent again in a new chat, which has nothing to load", () => {
    const state = run(cut, { type: "open", chatId: null }, listed(A));
    expect(unansweredOf(state)).toMatchObject([{ requestId: "1", chatId: null, state: "failed" }]);
    expect(open(run(state, { type: "created", chatId: "new", title: "New chat", at: NOW }))).toEqual(["1 failed"]);
  });

  it("is not kept any more, for that was with its chat", () => {
    const state = start(send("1", "one", NOW, B), failure("1"), listed(A));
    expect(fateOf(state.outgoing[0], state.startedAt, NOW + SECOND)).toBe("gone");
  });
});
