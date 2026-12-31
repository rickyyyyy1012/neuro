import { describe, expect, it } from "vitest";

import {
  age, blocksOf, type ChatAction, type ChatState, dayLabel, entriesOf, findChat, groupsOf, initialState, isBeingRead, plainReaction, problemText, reduce, shownChats,
  SUGGESTIONS, textHash, unansweredOf, withSuggestion,
} from "./chat";
import type { ChatInfo, HistoryMessage, ReplyEvent, UserMessageEvent } from "./types";

const NOW = Date.parse("2026-12-23T14:00:00Z");
const A = "2026-12-23-1200";
const B = "2026-12-23-1100";

const chat = (chat_id: string, title: string, message_count = 2): ChatInfo => ({ chat_id, title, updated_at: "2026-12-23T12:00:00Z", message_count });
/** A chat that the user began with these words, so they are its title. */
const named = (chat_id: string, title: string): ChatInfo => ({ ...chat(chat_id, title), auto_title: true });
const message = (role: "user" | "assistant", content: string, at = NOW, as?: string): HistoryMessage =>
  ({ ts: new Date(at).toISOString(), role, content, ...(as && { as }) });
const reply = (fields: Partial<ReplyEvent> = {}): ChatAction => ({
  type: "event", at: NOW,
  event: {
    type: "reply", id: "r1", reply: "hello", mood: {}, source: "chat", input_source: "terminal", display: "terminal", speak: false,
    request_id: null, chat_id: null, user_text: "hi", has_image: false, ...fields,
  },
});
const fromDiscord = (fields: Partial<UserMessageEvent> = {}, at = NOW): ChatAction => ({
  type: "event", at,
  event: {
    type: "user_message", text: "hi", source: "discord", chat_id: "Companion", request_id: "d1", has_image: false,
    speaker: { id: "1", name: "Sam", is_owner: true }, ...fields,
  },
});
const send = (requestId: string, text = requestId, chatId: string | null = A, at = NOW): ChatAction => ({ type: "send", requestId, chatId, text, at });
const failure = (error: string, request_id?: string, merged?: string[]): ChatAction =>
  ({ type: "event", at: NOW, event: { type: "error", error, request_id, merged } });
const loaded = (messages: HistoryMessage[], askedAt = NOW, chatId = A): ChatAction => ({ type: "loaded", chatId, messages, askedAt });

const run = (state: ChatState, ...actions: ChatAction[]) => actions.reduce(reduce, state);
/** "Companion" is open and is the active chat; "Trip" is another one. */
const start = (...actions: ChatAction[]) => run(
  initialState(),
  { type: "listed", chats: [chat(A, "Companion"), chat(B, "Trip")] },
  { type: "status", activeChat: { chat_id: A, title: "Companion" } },
  loaded([]),
  ...actions,
);
/** What is shown of the open chat: "u" the user, "n" Neuro, with the chat's title if it is another one. */
const shown = (state: ChatState) =>
  entriesOf(state).map((entry) => `${entry.role === "user" ? "u" : "n"}: ${entry.text}${entry.chat ? ` @${entry.chat.title}` : ""}`);
const waiting = (state: ChatState) => state.outgoing.map(({ requestId, state: now }) => `${requestId} ${now}`);

describe("which chat is open", () => {
  const chats = [chat("2026-12-23-1300", "New chat", 0), chat(A, "Companion"), chat(B, "Trip")];

  it("is the newest one with a message, or the one from last time", () => {
    expect(run(initialState(), { type: "listed", chats }).openId).toBe(A);
    expect(run(initialState({ openId: B }), { type: "listed", chats }).openId).toBe(B);
  });

  it("is the newest one if the last one was deleted, and a new one if there is none", () => {
    expect(run(initialState({ openId: "2020-01-01-0000" }), { type: "listed", chats }).openId).toBe(A);
    expect(run(initialState({ openId: B }), { type: "listed", chats: [] })).toMatchObject({ openId: null, history: [] });
    expect(start({ type: "open", chatId: B }, { type: "listed", chats: [chat(A, "Companion")] }).openId).toBe(A);
  });

  it("stays a new chat when the list comes", () => {
    expect(start({ type: "open", chatId: null }, { type: "listed", chats }).openId).toBeNull();
  });

  it("lists by title, without chats that never got a message", () => {
    const titles = (query?: string, openId: string | null = A) => shownChats({ chats, openId, outgoing: [] }, query).map(({ title }) => title);
    expect(titles()).toEqual(["Companion", "Trip"]);
    expect(titles(" tRi ")).toEqual(["Trip"]);
    expect(titles("", chats[0].chat_id)).toEqual(["New chat", "Companion", "Trip"]);
  });

  it("lists an empty chat as long as a message waits in it, or failed", () => {
    const state = start({ type: "listed", chats }, send("one", "one", chats[0].chat_id), failure("busy", "one"));
    expect(shownChats(state).map(({ title }) => title)).toContain("New chat");
    expect(shownChats(run(state, { type: "discard", requestId: "one" })).map(({ title }) => title)).not.toContain("New chat");
  });

  it("does not lose what failed in a chat that was deleted", () => {
    const without: ChatAction = { type: "listed", chats: [chat(A, "Companion")] };
    const sent = start(send("one", "one", B));
    expect(unansweredOf(run(sent, failure("busy", "one"), without))).toMatchObject([{ text: "one", state: "failed" }]);
    expect(unansweredOf(run(sent, without))).toEqual([]); // it may still be answered
    expect(unansweredOf(run(sent, without, failure("busy", "one")))).toMatchObject([{ text: "one", state: "failed" }]);
    expect(unansweredOf(run(sent, without, { type: "failed", requestId: "one", problem: "x" }))).toHaveLength(1);
  });

  it("opens the newest one after the open one was deleted here, and a new one after the last", () => {
    const state = start(loaded([message("user", "a")]), { type: "deleted", chatId: A });
    expect(state).toMatchObject({ openId: B, history: null, visited: {} });
    expect(state.chats).toEqual([chat(B, "Trip")]);
    expect(run(state, { type: "deleted", chatId: B })).toMatchObject({ openId: null, history: [], chats: [] });
  });

  it("stays open when another one is deleted here, and what failed in that one is gone", () => {
    const state = start(loaded([message("user", "a")]), send("one", "one", B), failure("busy", "one"), send("two", "two", A));
    expect(state.unread).toEqual([B]);
    const after = run(state, { type: "deleted", chatId: B }, { type: "listed", chats: [chat(A, "Companion")] });
    expect(after).toMatchObject({ openId: A, unread: [] });
    expect(waiting(after)).toEqual(["two waiting"]);
    expect(shown(after)).toEqual(["u: a"]);
  });

  it("shows a chat that was open before at once", () => {
    const state = start(loaded([message("user", "a"), message("assistant", "b")]), { type: "open", chatId: B });
    expect(state.history).toBeNull();
    expect(shown(run(state, { type: "open", chatId: A }))).toEqual(["u: a", "n: b"]);
  });

  it("ignores the messages of a chat that is not open any more", () => {
    expect(start({ type: "open", chatId: B }, loaded([message("user", "a")])).history).toBeNull();
  });
});

describe("the list by age", () => {
  const local = (...time: [number, number, number, number, number]) => new Date(...time).toISOString();
  const said = (chat_id: string, updated_at: string): ChatInfo => ({ ...chat(chat_id, chat_id), updated_at });
  const show = (now: string, ...chats: ChatInfo[]) =>
    groupsOf(chats, Date.parse(now)).map(({ label, chats }) => `${label}: ${chats.map(({ chat_id }) => chat_id).join(" ")}`);

  it("goes by calendar days, not by hours", () => {
    expect(show(
      local(2026, 11, 23, 1, 0),
      said("a", local(2026, 11, 23, 0, 0)), said("b", local(2026, 11, 22, 23, 59)), said("c", local(2026, 11, 22, 0, 0)),
      said("d", local(2026, 11, 21, 23, 59)), said("e", local(2026, 11, 16, 0, 0)), said("f", local(2026, 11, 15, 23, 59)),
    )).toEqual(["Today: a", "Yesterday: b c", "Last 7 days: d e", "Earlier: f"]);
  });

  it("knows yesterday across a new year, and when the clocks change", () => {
    expect(show(local(2027, 0, 1, 9, 0), said("a", local(2026, 11, 31, 0, 5)))).toEqual(["Yesterday: a"]);
    expect(show(local(2026, 9, 26, 0, 30), said("a", local(2026, 9, 25, 0, 10)))).toEqual(["Yesterday: a"]); // 25 hours in Europe
    expect(show(local(2026, 2, 30, 0, 30), said("a", local(2026, 2, 28, 23, 50)))).toEqual(["Last 7 days: a"]); // 23 hours
  });

  it("keeps the order inside a group, and leaves out the empty ones", () => {
    expect(show(
      local(2026, 11, 23, 12, 0),
      said("a", local(2026, 11, 23, 8, 0)), said("old", local(2025, 0, 1, 8, 0)), said("b", local(2026, 11, 23, 11, 0)), said("c", local(2026, 11, 23, 9, 0)),
    )).toEqual(["Today: a b c", "Earlier: old"]);
    expect(show(local(2026, 11, 23, 12, 0))).toEqual([]);
  });

  it("has a place for a date that nobody can read, and for one ahead of the clock", () => {
    expect(show(local(2026, 11, 23, 12, 0), said("a", ""), said("b", "soon"), said("c", local(2026, 11, 24, 8, 0)))).toEqual(["Today: c", "Earlier: a b"]);
  });
});

describe("a suggestion", () => {
  const [first, second] = SUGGESTIONS;

  it("fills an empty message box, and takes the place of another one", () => {
    expect(withSuggestion("", first)).toBe(first);
    expect(withSuggestion(" \n", first)).toBe(first);
    expect(withSuggestion(first, second)).toBe(second);
    expect(withSuggestion(second, second)).toBe(second);
  });

  it("never takes the place of what the user typed", () => {
    const both = withSuggestion("hey\nyou ", first);
    expect(both).toBe(`hey\nyou\n${first}`);
    expect(withSuggestion(both, second)).toBe(`hey\nyou\n${second}`);
    expect(withSuggestion(`${first} Really.`, second)).toBe(`${first} Really.\n${second}`);
  });
});

describe("the chat of an event", () => {
  const chats = [chat(A, "Trip"), chat(B, "Trip"), chat("2026-12-01-0900", A)];

  it("goes by id, then by title, the newest first", () => {
    const activeChat = { chat_id: null, title: "Companion" };
    expect(findChat({ chats, activeChat }, A)).toEqual({ id: A, title: "Trip" });
    expect(findChat({ chats, activeChat }, "Trip").id).toBe(A);
    expect(findChat({ chats, activeChat }, "general")).toEqual({ id: null, title: "general" });
  });

  it("is the active chat without a name, also while that does not exist", () => {
    expect(findChat({ chats, activeChat: { chat_id: B, title: "Trip" } }, null).id).toBe(B);
    expect(findChat({ chats, activeChat: { chat_id: null, title: "Trip" } }, undefined).id).toBe(A);
    expect(findChat({ chats: null, activeChat: null }, null).id).toBeNull();
  });

  it("is never one that took this title from its first message", () => {
    const own = named("2026-12-23-1300", "Companion");
    const both = [own, chat(A, "Companion")];
    expect(findChat({ chats: both, activeChat: null }, "Companion").id).toBe(A);
    expect(findChat({ chats: both, activeChat: { chat_id: null, title: "Companion" } }, null).id).toBe(A);
    expect(findChat({ chats: [own], activeChat: null }, "Companion")).toEqual({ id: null, title: "Companion" });
  });

  // Passes without the rule above too: it shows what that rule must leave alone.
  it("is still such a chat by its id, and by title one from a service that does not say", () => {
    const own = named("2026-12-23-1300", "Companion");
    expect(findChat({ chats: [own, chat(A, "Companion")], activeChat: null }, own.chat_id)).toEqual({ id: own.chat_id, title: "Companion" });
    expect(findChat({ chats: [{ ...own, auto_title: false }], activeChat: null }, "Companion").id).toBe(own.chat_id);
    expect(findChat({ chats: [chat(A, "Companion")], activeChat: null }, "Companion").id).toBe(A);
  });

  it("keeps a channel's messages out of an open chat that begins with the channel's title", () => {
    const own = named("2026-12-23-1300", "Companion");
    const state = start(
      { type: "listed", chats: [own, chat(A, "Companion"), chat(B, "Trip")] },
      { type: "open", chatId: own.chat_id }, loaded([], NOW, own.chat_id),
      fromDiscord(), reply({ input_source: "discord", request_id: "d1", chat_id: "Companion" }),
    );
    expect(shown(state)).toEqual(["u: hi @Companion", "n: hello @Companion"]);
    expect(entriesOf(state).map((entry) => entry.chat?.id)).toEqual([A, A]);
  });

  it("does not take such a chat, when the list has it, for the one that a message named before", () => {
    const waits = run(
      initialState(),
      { type: "listed", chats: [chat(B, "Trip")] }, { type: "status", activeChat: { chat_id: null, title: "Companion" } },
      loaded([], NOW, B), fromDiscord(),
    );
    expect(entriesOf(waits)[0].chat).toEqual({ id: null, title: "Companion" });
    const listed = run(waits, { type: "listed", chats: [named("2026-12-23-1300", "Companion"), chat(B, "Trip")] });
    expect(entriesOf(listed)[0].chat).toEqual({ id: null, title: "Companion" });
  });
});

describe("a message from here", () => {
  it("waits for the answer with its id", () => {
    const state = start(send("1", "hi"));
    expect(unansweredOf(state)).toMatchObject([{ text: "hi", state: "waiting" }]);
    expect(shown(state)).toEqual([]);
    const done = run(state, reply({ request_id: "1", chat_id: A }));
    expect(shown(done)).toEqual(["u: hi", "n: hello"]);
    expect(done.outgoing).toEqual([]);
  });

  it("is answered together with those before it", () => {
    const state = start(send("1"), send("2"), send("3"), reply({ request_id: "1", chat_id: A, user_text: "1", reply: "one" }));
    expect(waiting(state)).toEqual(["2 waiting", "3 waiting"]);
    const done = run(state, reply({ request_id: "3", merged: ["2"], chat_id: A, user_text: "2\n3", reply: "both" }));
    expect(done.outgoing).toEqual([]);
    expect(shown(done)).toEqual(["u: 1", "n: one", "u: 2\n3", "n: both"]);
  });

  it("stays with the reason if it failed, and is replaced by the next try", () => {
    const state = start(send("1"), failure("busy", "1"));
    expect(state.outgoing).toMatchObject([{ state: "failed", problem: problemText({ error: "busy" }) }]);
    expect(shown(state)).toEqual([]);
    expect(waiting(run(state, { ...send("2", "1"), retryOf: "1" } as ChatAction))).toEqual(["2 waiting"]);
    expect(run(state, { type: "discard", requestId: "1" }).outgoing).toEqual([]);
  });

  it("becomes one message with those that failed together", () => {
    const state = start(send("1"), send("2"), send("3"), failure("GeminiError", "2", ["1"]));
    expect(state.outgoing).toMatchObject([{ requestId: "2", text: "1\n2", state: "failed" }, { requestId: "3", state: "waiting" }]);
  });

  it("is not touched by an error of someone else, or without an id", () => {
    const state = start(send("1"));
    expect(run(state, failure("busy", "x"), failure("invalid_json"))).toEqual(state);
  });

  it("does not land in the chat that was opened meanwhile", () => {
    const state = start(send("1"), { type: "open", chatId: B }, loaded([], NOW, B));
    expect(unansweredOf(state)).toEqual([]);
    const done = run(state, reply({ request_id: "1", chat_id: A }));
    expect(shown(done)).toEqual([]);
    expect(done).toMatchObject({ outgoing: [], unread: [A] });
    expect(run(done, { type: "open", chatId: A }).unread).toEqual([]);
  });

  it("is still there, waiting or failed, when its chat is opened again", () => {
    const state = start(send("1"), { type: "open", chatId: B }, failure("busy", "1"));
    expect(state.unread).toEqual([A]);
    expect(unansweredOf(run(state, { type: "open", chatId: A }))).toMatchObject([{ requestId: "1", state: "failed" }]);
  });
});

describe("the first message of a new chat", () => {
  const draft = (...actions: ChatAction[]) => start({ type: "open", chatId: null }, send("1", "hi", null), ...actions);

  it("moves into the chat that is made for it", () => {
    const state = draft(send("2", "there", null), { type: "created", chatId: "new", title: "New chat", at: NOW });
    expect(state).toMatchObject({ openId: "new", history: [] });
    expect(state.chats?.map(({ chat_id }) => chat_id)).toEqual(["new", A, B]);
    expect(unansweredOf(state)).toMatchObject([{ requestId: "1", chatId: "new" }, { requestId: "2", chatId: "new" }]);
  });

  it("does not take the user back if another chat was opened meanwhile", () => {
    const state = draft({ type: "open", chatId: B }, { type: "created", chatId: "new", title: "New chat", at: NOW });
    expect(state.openId).toBe(B);
    expect(state.outgoing).toMatchObject([{ chatId: "new" }]);
  });

  it("can fail before there is a chat", () => {
    const state = draft({ type: "failed", requestId: "1", problem: "no" });
    expect(unansweredOf(state)).toMatchObject([{ state: "failed", problem: "no" }]);
    expect(unansweredOf(run(state, { type: "open", chatId: A }, { type: "open", chatId: null }))).toHaveLength(1);
  });
});

describe("a lost connection", () => {
  const lost = start(send("1", "one"), send("2", "two"), { type: "disconnected" });

  it("shows, but takes nothing away", () => {
    expect(waiting(lost)).toEqual(["1 lost", "2 lost"]);
    const idle = start();
    expect(run(idle, { type: "disconnected" })).toBe(idle);
  });

  it("finds in the history what was answered, also as one turn", () => {
    const state = run(lost, loaded([message("user", "one\ntwo", NOW + 3000), message("assistant", "ok", NOW + 3000)], NOW + 5000));
    expect(state.outgoing).toEqual([]);
    expect(shown(state)).toEqual(["u: one\ntwo", "n: ok"]);
  });

  it("keeps what was not, for another try", () => {
    const old = message("user", "two", NOW - 60_000); // said before
    const state = run(lost, loaded([old, message("user", "one", NOW + 3000), message("assistant", "ok", NOW + 3000)], NOW + 5000));
    expect(state.outgoing).toMatchObject([{ requestId: "2", text: "two", state: "failed" }]);
  });

  it("waits with messages to other chats until those are loaded", () => {
    const state = run(lost, { type: "open", chatId: B }, loaded([], NOW + 5000, B));
    expect(waiting(state)).toEqual(["1 lost", "2 lost"]);
  });

  it("still takes an answer that comes late", () => {
    const state = run(lost, loaded([], NOW + 5000), reply({ request_id: "2", merged: ["1"], chat_id: A, user_text: "one\ntwo" }));
    expect(state.outgoing).toEqual([]);
    expect(shown(state)).toEqual(["u: one\ntwo", "n: hello"]);
  });
});

describe("a failed message and the next answer", () => {
  const failed = start(send("1", "one"), failure("GeminiServerError", "1"));
  const next = run(failed, send("2", "two", A, NOW + 5000), reply({ request_id: "2", chat_id: A, user_text: "two" }));
  const both = [message("user", "one", NOW + 9000), message("user", "two", NOW + 9000), message("assistant", "hello", NOW + 9000)];

  it("is loaded again, and shown once if Neuro has read it with the next one", () => {
    expect(next.reloads).toBeGreaterThan(failed.reloads);
    const state = run(next, loaded(both, NOW + 9500));
    expect(state.outgoing).toEqual([]);
    expect(shown(state)).toEqual(["u: one", "u: two", "n: hello"]);
  });

  it("cannot be sent again while that is not known", () => {
    const waitingFor = (state: ChatState) => isBeingRead(state.outgoing[0], unansweredOf(state));
    expect(waitingFor(failed)).toBe(false);
    expect(waitingFor(run(failed, send("2", "two")))).toBe(true);
    expect(waitingFor(next)).toBe(true);
    expect(waitingFor(run(next, loaded(both.slice(1), NOW + 9500)))).toBe(false);
  });

  it("can be sent again at once if Neuro never had it", () => {
    const state = start(send("1", "one"), failure("busy", "1"), send("2", "two"));
    expect(state.outgoing[0]).toMatchObject({ state: "failed", kept: false });
    expect(isBeingRead(state.outgoing[0], unansweredOf(state))).toBe(false);
  });

  it("is checked too when the answer came while another chat was open", () => {
    const away = run(failed, send("2", "two"), { type: "open", chatId: B }, reply({ request_id: "2", chat_id: A, user_text: "two" }));
    expect(away.outgoing).toMatchObject([{ requestId: "1", checking: true }]);
    expect(run(away, { type: "open", chatId: A }, loaded(both, NOW + 9500)).outgoing).toEqual([]);
  });

  it("is not gone because of the same words said before", () => {
    expect(run(next, loaded([message("user", "one", NOW - 60_000)], NOW + 9500)).outgoing).toHaveLength(1);
  });
});

describe("history and events", () => {
  const turn = [message("user", "hi", NOW - 20), message("assistant", "hello", NOW - 10)];

  it("do not show a turn twice, whichever comes first", () => {
    expect(shown(start(send("1", "hi"), reply({ request_id: "1", chat_id: A }), loaded(turn, NOW - 500)))).toEqual(["u: hi", "n: hello"]);
    expect(shown(start(send("1", "hi"), loaded(turn, NOW - 500), reply({ request_id: "1", chat_id: A })))).toEqual(["u: hi", "n: hello"]);
    expect(shown(start(loaded(turn, NOW - 500), reply({ input_source: "discord", chat_id: "Companion" })))).toEqual(["u: hi", "n: hello"]);
  });

  it("do not show a Discord message twice that was loaded with its answer before its event came", () => {
    const events = [fromDiscord(), reply({ input_source: "discord", request_id: "d1" })];
    const turn = [message("user", "hi"), message("assistant", "hello")];
    expect(shown(start(loaded(turn), ...events))).toEqual(["u: hi", "n: hello"]);
    expect(shown(start(loaded([message("user", "hi")]), fromDiscord({ source: "discord-reaction" })))).toEqual(["u: hi"]);
    expect(shown(start(loaded([message("user", "hi"), message("assistant", "what?")]), ...events))) // said again
      .toEqual(["u: hi", "n: what?", "u: hi", "n: hello"]);
  });

  it("keep a turn that the history was read too early for", () => {
    expect(shown(start(reply(), loaded([message("user", "old", NOW - 99_000)], NOW - 500)))).toEqual(["u: old", "u: hi", "n: hello"]);
  });

  it("keep the same words said again", () => {
    const again = start(loaded(turn, NOW - 500), { ...reply(), at: NOW + 60_000 } as ChatAction);
    expect(shown(again)).toEqual(["u: hi", "n: hello", "u: hi", "n: hello"]);
    expect(shown(start(reply(), reply(), loaded(turn, NOW - 500)))).toEqual(["u: hi", "n: hello", "u: hi", "n: hello"]);
  });

  it("drop what the service never stored, such as a Discord message without an answer", () => {
    expect(shown(start(fromDiscord({}, NOW - 5000), loaded([], NOW)))).toEqual([]);
  });

  it("know a message that is only an image", () => {
    const state = start(fromDiscord({ text: "", has_image: true }), loaded([message("user", "[image]", NOW + 1000)], NOW + 2000));
    expect(entriesOf(state)).toMatchObject([{ text: "", image: true, speaker: "Sam" }]);
  });

  it("know from the history that a picture came with a message", () => {
    const picture = { ...message("user", "look"), image: "True" };
    expect(entriesOf(start(loaded([picture, message("user", "[image]"), message("user", "hi")]))))
      .toMatchObject([{ text: "look", image: true }, { text: "", image: true }, { text: "hi" }]);
    expect(entriesOf(start(loaded([message("user", "hi")])))[0].image).toBeUndefined();
  });

  it("keep the label of a message through any number of reloads", () => {
    const messages = [message("user", "hi", NOW + 900), message("assistant", "hello", NOW + 900)];
    const state = start(fromDiscord(), reply({ input_source: "discord", request_id: "d1", chat_id: "Companion" }), loaded(messages), loaded(messages));
    expect(entriesOf(state)).toMatchObject([{ via: "Discord", speaker: "Sam", text: "hi" }, { text: "hello" }]);
  });

  it("load a roleplay again, because only the history says who speaks", () => {
    expect(start(loaded([message("assistant", "The lamp.", NOW - 60_000, "Keeper")]), reply()).reloads).toBe(1);
    expect(start(loaded([message("assistant", "Hey.", NOW - 60_000)]), reply()).reloads).toBe(0);
  });

  it("load a chat again after its first answer, which may be that of a roleplay character", () => {
    const state = start(reply());
    expect(state.reloads).toBe(1);
    expect(entriesOf(run(state, loaded([message("user", "hi"), message("assistant", "hello", NOW, "Keeper")])))).toMatchObject([{ text: "hi" }, { as: "Keeper" }]);
  });
});

describe("the key of a message", () => {
  const keys = (state: ChatState) => entriesOf(state).map(({ key }) => key);
  const turn = [message("user", "hi", NOW + 10), message("assistant", "hello", NOW + 20)];
  const answered = start(send("1", "hi"), reply({ request_id: "1", chat_id: A }));

  it("stays from sending to every reload", () => {
    const before = keys(answered);
    expect(before[0]).toBe("1");
    const again = run(answered, loaded(turn, NOW + 500), loaded(turn, NOW + 900));
    expect(keys(again)).toEqual(before);
    const more = run(again, loaded([...turn, message("user", "more", NOW + 5000)], NOW + 6000));
    expect(keys(more).slice(0, 2)).toEqual(before);
  });

  it("stays when another chat was open meanwhile, also if a message was stored between", () => {
    const old = run(start(loaded([message("user", "a", NOW - 9000)])), send("1", "hi"), reply({ request_id: "1", chat_id: A }));
    const back = run(old, { type: "open", chatId: B }, { type: "open", chatId: A });
    expect(keys(back)).toEqual(keys(old));
    const messages = [message("user", "a", NOW - 9000), message("user", "missed", NOW + 5), ...turn];
    const after = keys(run(back, loaded(messages, NOW + 500)));
    expect([after[0], ...after.slice(2)]).toEqual(keys(old));
    expect(new Set(after).size).toBe(4);
  });

  it("goes to one bubble if quick messages came back as one answer, and none is left waiting", () => {
    const sent = start(send("1", "one"), send("2", "two"), send("3", "three"));
    const state = run(sent, reply({ request_id: "3", merged: ["1", "2"], chat_id: A, user_text: "one\ntwo\nthree" }));
    expect(state.outgoing).toEqual([]);
    const stays = keys(state);
    expect(stays[0]).toBe("1");
    const joined = [message("user", "one\ntwo\nthree", NOW + 10), message("assistant", "hello", NOW + 20)];
    expect(keys(run(state, loaded(joined, NOW + 500)))).toEqual(stays);
  });

  it("is that of the message sent if only the history has the answer", () => {
    const state = start(send("1", "hi"), { type: "disconnected" }, loaded(turn, NOW + 500));
    expect(keys(state)[0]).toBe("1");
  });

  it("is never there twice", () => {
    const state = start(loaded([message("user", "a"), message("user", "b"), message("user", "c")]));
    const cut = run(state, loaded([message("user", "b"), message("user", "x"), message("user", "y")]));
    expect(new Set(keys(cut)).size).toBe(3);
  });

  it("goes with one view for a new chat, before and after it has an id", () => {
    const fresh = start({ type: "open", chatId: null });
    expect(run(fresh, send("1", "hi", null), { type: "created", chatId: "new", title: "New chat", at: NOW }).view).toBe(fresh.view);
    expect(run(fresh, { type: "open", chatId: A }).view).not.toBe(fresh.view);
  });
});

describe("the transcript", () => {
  const DAY = 24 * 3_600_000;
  const show = (state: ChatState, first = 0) => blocksOf(entriesOf(state).slice(first), unansweredOf(state), NOW);
  const old = [message("user", "a", NOW - DAY), message("assistant", "b", NOW - DAY + 1000), message("user", "c", NOW - 5000)];

  it("has the days between the messages, and one list for all", () => {
    const state = start(loaded(old), send("1", "hi"));
    expect(show(state).map((block) => (block.kind === "day" ? block.label : block.kind === "message" && block.sent ? "sent" : block.kind)))
      .toEqual(["Yesterday", "message", "message", "Today", "message", "sent"]);
  });

  it("keeps the key of a block when its message is answered, or older ones are shown", () => {
    const sent = start(loaded(old), send("1", "hi"));
    const before = show(sent).map(({ key }) => key);
    expect(show(run(sent, reply({ request_id: "1", chat_id: A }))).map(({ key }) => key).slice(0, before.length)).toEqual(before);
    const day = show(sent, 1)[0].key;
    expect(day).toBe(before[0]);
  });

  it("sets messages of another chat apart, and gives a day that comes back a key of its own", () => {
    const state = start(
      loaded(old), fromDiscord({ chat_id: "Trip" }), reply({ input_source: "discord", request_id: "d1", chat_id: "Trip" }),
      { ...send("1"), at: NOW - DAY } as ChatAction);
    const blocks = show(state);
    expect(blocks.at(-2)).toMatchObject({ kind: "other", chat: { title: "Trip" }, entries: [{ text: "hi" }, { text: "hello" }] });
    expect(blocks.at(-1)).toMatchObject({ kind: "message", sent: { requestId: "1" } });
    const back = [message("user", "a", NOW), message("user", "b", NOW - DAY), message("user", "c", NOW)];
    const keys = show(start(loaded(back))).map(({ key }) => key);
    expect(new Set(keys).size).toBe(keys.length);
  });
});

describe("labels, which the history does not know", () => {
  const turn = (at = NOW + 40_000) => [message("user", "hi", at), message("assistant", "hello", at)];
  const kept = (state: ChatState) => ({ openId: A, labels: JSON.parse(JSON.stringify(state.labels)) });

  it("are there again after a restart of the app, without the text of the message", () => {
    const quoted = { message_id: "9", author_name: "Neuro", is_from_bot: true, content: "so?" };
    const state = start(fromDiscord({ reply_to: quoted }));
    expect(JSON.stringify(state.labels)).not.toContain('"hi"');
    const again = run(initialState(kept(state)), { type: "listed", chats: [chat(A, "Companion")] }, loaded(turn()));
    expect(entriesOf(again)).toMatchObject([{ via: "Discord", speaker: "Sam", quote: { name: "Neuro", text: "so?" }, text: "hi" }, { text: "hello" }]);
    expect(entriesOf(again)[1].via).toBeUndefined();
  });

  it("are there for a message that came while another chat was open", () => {
    const state = start({ type: "open", chatId: B }, loaded([], NOW, B), fromDiscord(), { type: "open", chatId: A }, loaded(turn()));
    expect(entriesOf(state)[0]).toMatchObject({ via: "Discord", speaker: "Sam" });
  });

  it("do not go to the same words said at another time, or by Neuro", () => {
    const saved = kept(start(fromDiscord()));
    for (const messages of [turn(NOW - 60_000), turn(NOW + 3_600_000), [message("assistant", "hi", NOW + 1000)]]) {
      expect(entriesOf(run(initialState(saved), loaded(messages))).map(({ via }) => via).filter(Boolean)).toEqual([]);
    }
  });

  it("go with their chat, and the oldest ones when there are too many", () => {
    let state = start(...Array.from({ length: 320 }, (_, n) => fromDiscord({ text: `${n}`, request_id: `${n}` })), fromDiscord({ chat_id: "Trip" }));
    expect(state.labels[A]).toHaveLength(300);
    expect(state.labels[A][0].hash).toBe(textHash("20"));
    state = run(state, { type: "deleted", chatId: A });
    expect(Object.keys(state.labels)).toEqual([B]);
    expect(run(state, { type: "listed", chats: [] }).labels).toEqual({});
  });
});

describe("a restart of the app", () => {
  it("does not lose what had no answer", () => {
    const before = start(send("one", "what now"), send("two", "and then"), send("three"), failure("busy", "three"));
    const state = run(initialState({ openId: A, outgoing: before.outgoing }), { type: "listed", chats: [chat(A, "Companion")] });
    expect(waiting(state)).toEqual(["one lost", "two lost", "three failed"]);
    expect(waiting(run(state, loaded([message("user", "what now"), message("assistant", "Tea.")])))).toEqual(["two failed", "three failed"]);
  });
});

describe("events from elsewhere", () => {
  it("shows a Discord message once, with who wrote it and what it answers", () => {
    const quoted = { message_id: "9", author_name: "Neuro", is_from_bot: true, content: `so \n ${"x".repeat(80)}` };
    const state = start(
      fromDiscord({ reply_to: quoted, has_image: true }), reply({ input_source: "discord", request_id: "d1", chat_id: "Companion", has_image: true }),
    );
    expect(entriesOf(state)).toMatchObject([
      { role: "user", text: "hi", via: "Discord", speaker: "Sam", image: true, quote: { name: "Neuro", text: `so ${"x".repeat(57)}…` } },
      { role: "assistant", text: "hello" },
    ]);
  });

  it("shows what was said if only the answer was seen", () => {
    expect(entriesOf(start(reply({ input_source: "discord-voice", request_id: "d1" })))).toMatchObject([{ via: "Discord voice", text: "hi" }, {}]);
  });

  it("does not name the person again for a reaction", () => {
    const text = '[Sam reacted \u{1F602} to your message: "ha"]';
    const [entry] = entriesOf(start(fromDiscord({ source: "discord-reaction", text })));
    expect(entry).toMatchObject({ via: "Discord", text });
    expect(entry.speaker).toBeUndefined();
  });

  it("shows turns of the terminal, screenshots, watches, briefs and what Neuro says by herself", () => {
    const state = start(
      reply(),
      reply({ input_source: "screenshot", user_text: "", has_image: true }),
      reply({ input_source: "terminal", user_text: "look", has_image: true }),
      reply({ input_source: "watch", user_text: "(screen)", has_image: true }),
      reply({ input_source: "brief", user_text: "", reply: "Today: rain." }),
      reply({ type: "proactive", input_source: "proactive", request_id: undefined, chat_id: undefined, user_text: undefined, reply: "bored" }),
    );
    expect(entriesOf(state).map(({ role, via, text }) => [role[0], via, text])).toEqual([
      ["u", undefined, "hi"], ["a", undefined, "hello"], ["u", "Screenshot", ""], ["a", undefined, "hello"], ["u", "Screenshot", "look"],
      ["a", undefined, "hello"], ["u", "Watch", "(screen)"], ["a", undefined, "hello"], ["a", "Daily brief", "Today: rain."], ["a", undefined, "bored"],
    ]);
  });

  it("names the chat if it is another one, until the open one is loaded again", () => {
    const state = start(
      { type: "open", chatId: B }, loaded([message("user", "a", NOW - 60_000)], NOW - 500, B),
      fromDiscord(), reply({ input_source: "discord", request_id: "d1", chat_id: "Companion" }), reply({ chat_id: "general", user_text: "yo" }),
    );
    expect(shown(state)).toEqual(["u: a", "u: hi @Companion", "n: hello @Companion", "u: yo @general", "n: hello @general"]);
    expect(entriesOf(state)[1].chat?.id).toBe(A);
    expect(shown(run(state, loaded([message("user", "a", NOW - 60_000)], NOW - 500, B)))).toEqual(["u: a"]);
    expect(shown(run(state, { type: "open", chatId: A }, { type: "open", chatId: B }))).toEqual(["u: a"]);
  });

  it("learns the name of a new chat from the next list", () => {
    const state = start(reply({ chat_id: "2026-12-23-1500" }), reply({ chat_id: "general" }));
    expect(shown(state)[0]).toBe("u: hi @2026-12-23-1500");
    const chats = [chat("2026-12-23-1500", "Plans"), chat("2026-12-23-1501", "general"), chat(A, "Companion")];
    const listed = run(state, { type: "listed", chats });
    expect(entriesOf(listed).map((entry) => entry.chat)).toEqual([
      { id: "2026-12-23-1500", title: "Plans" }, { id: "2026-12-23-1500", title: "Plans" },
      { id: "2026-12-23-1501", title: "general" }, { id: "2026-12-23-1501", title: "general" },
    ]);
    expect(entriesOf(run(listed, { type: "listed", chats: [chat(A, "Companion")] }))[0].chat?.title).toBe("Plans");
  });

  it("sets everything apart from a chat that does not exist yet", () => {
    expect(shown(start({ type: "open", chatId: null }, reply({ chat_id: null })))).toEqual(["u: hi @Companion", "n: hello @Companion"]);
  });
});

describe("texts", () => {
  it("explains an error", () => {
    expect(problemText({ error: "GeminiError", detail: "invalid JSON" })).toBe("Neuro could not answer: invalid JSON");
    expect(problemText({ error: "RuntimeError" })).toBe("Neuro could not answer: RuntimeError");
    expect(problemText({ error: "timeout", detail: "120 s" })).toContain("took too long");
    expect(problemText({ error: "GeminiBlockedError", detail: "Gemini's filters stopped this (SAFETY)" })).toContain("another way");
  });

  it("makes a sentence of a reaction only", () => {
    expect(plainReaction('[Sam P reacted \u{1F602} to your message: "it "was"\nme"]')).toBe('Sam P reacted \u{1F602} to “it "was" me”');
    expect(plainReaction("[laugh] hi")).toBe("[laugh] hi");
  });

  it("keeps ages short", () => {
    const minute = 60_000;
    const ages = [-1, 0.5, 5, 59, 60, 23.9 * 60, 24 * 60, 6.5 * 24 * 60, 9 * 24 * 60].map((n) => age(NOW - n * minute, NOW));
    expect(ages).toEqual(["now", "now", "5 min", "59 min", "1 h", "23 h", "1 d", "6 d", "14 Dec"]);
  });

  it("names days", () => {
    const [noon, day] = [new Date(2026, 11, 23, 12).getTime(), 86_400_000];
    expect([0, 1, 2, 400].map((n) => dayLabel(noon - n * day, noon))).toEqual(["Today", "Yesterday", "Mon 21 Dec", "Tue, 18 Nov 2025"]);
  });
});

describe("the memories behind a reply", () => {
  const memories = { found: [3, 1], always: [2] };
  const last = (state: ChatState) => entriesOf(state).at(-1)?.memories;

  it("come with the event, and are there again when the chat is loaded", () => {
    const live = start(reply({ chat_id: A, memories }));
    expect(last(live)).toEqual(memories);
    expect(last(run(live, loaded([message("user", "hi"), { ...message("assistant", "hello"), memories }])))).toEqual(memories);
  });

  it("are not there for a reply without any", () => {
    expect(last(start(reply({ chat_id: A })))).toBeUndefined();
  });
});
