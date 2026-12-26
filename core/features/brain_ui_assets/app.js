// The page around the cloud: polling, tabs, search, the drawer. Fact texts come from Discord guests and a model: they
// are only ever set as text.
import { Cloud } from "./cloud.js";
import {
  bestMatch, clamp, cut, cutoffAt, diffNodes, displayName, formatWhen, isBefore, lastLearned, matches, memoryTimes, moodLines, newestMemory, newSince, plural, related,
  replayMs, replayValue, statLine, timeRange, topLayer, undoFor, updateLine,
} from "./logic.mjs";

const POLL_MS = 5000;
const TIMEOUT_MS = 10000;
const TOKEN_KEY = "neuro-brain-token";
const SEEN_KEY = "neuro-brain-seen"; // when the newest memory of the last visit came
const SAME_VISIT_MS = 10 * 60 * 1000;
const TOAST_MS = 4000;
const UNDO_MS = 12000;
const DONE = { pin: "Pinned.", boost: "Boosted.", forget: "Forgotten.", restore: "Remembered again." };
const NOT_DONE = {
  actions_disabled: "Changes are turned off in Neuro's settings.",
  not_found: "This memory has already changed.",
  database_too_old: "The memory's database is too old for this.",
};
const NARROW_PX = 820; // as in app.css
const EVENT_NAMES = { new_fact: "learned", retrieval: "recalled", consolidation: "consolidated", diary: "diary" };
const $ = (id) => document.getElementById(id);

const state = {
  token: "", timer: 0, busy: false, again: false, expired: false,
  acting: false, actions: 0, confirming: false, // actions: how many were done, to know an answer from before one
  group: null, range: null, time: 100, bloomSet: false,
  visited: false, leftAt: 0, fresh: new Set(), // fresh: the ids of what came since the last visit
  data: null, nodes: new Map(), people: new Map(), colors: new Map(), known: null,
  tab: "mind", query: "", zoomed: false, selected: null, opener: null, drawn: new Map(),
};

// ------------------------------------------------------------------ token

function readToken() {
  const url = new URL(window.location.href);
  const given = url.searchParams.get("token");
  try {
    if (!given) return sessionStorage.getItem(TOKEN_KEY) || "";
    sessionStorage.setItem(TOKEN_KEY, given);
    url.searchParams.delete("token"); // out of the address bar and the history; a reload finds it in the session
    window.history.replaceState(null, "", url);
  } catch {
    // No session storage: the token stays in the address, so that a reload works.
  }
  return given || "";
}

// ------------------------------------------------------------------ small helpers

function element(tag, text, className) {
  const made = document.createElement(tag);
  if (text !== undefined) made.textContent = text;
  if (className) made.className = className;
  return made;
}

function setText(id, text) {
  if ($(id).textContent !== text) $(id).textContent = text;
}

function notice(text) {
  setText("notice", text);
  $("notice").hidden = !text;
}

function online(name, text) {
  $("online").dataset.state = name;
  setText("online-text", text);
}

const personName = (speakerId) => state.people.get(speakerId) || displayName(speakerId, "");

function groupDot(name) {
  const dot = element("span", undefined, "dot");
  dot.style.setProperty("--dot", state.colors.get(name) || "");
  return dot;
}

function groupTag(name) {
  const tag = element("span", undefined, "tag");
  tag.append(groupDot(name), element("span", name));
  return tag;
}

function bar(share, label) {
  const made = element("span", undefined, "bar");
  made.style.setProperty("--share", `${clamp(share, 0, 1) * 100}%`);
  made.setAttribute("role", "img");
  made.setAttribute("aria-label", label);
  return made;
}

const importanceBar = (importance) => bar(importance / 5, `importance ${importance} of 5`);

// Fill a list again only if something in it changed, and leave the keyboard focus where it was.
function draw(id, signature, items) {
  const key = JSON.stringify(signature);
  if (state.drawn.get(id) === key) return;
  state.drawn.set(id, key);
  const focused = $(id).contains(document.activeElement) ? keyOf(document.activeElement) : undefined;
  $(id).replaceChildren(...items());
  if (focused) [...$(id).querySelectorAll("button")].find((button) => keyOf(button) === focused)?.focus({ preventScroll: true });
}

const keyOf = (part) => part?.dataset.node ?? part?.dataset.group;
const nothing = (tag, text) => [element(tag, text, "quiet")];

// ------------------------------------------------------------------ the cloud

let cloud = null;
try {
  cloud = new Cloud($("cloud"), $("labels"), { onHover: showTooltip, onSelect: (id) => (id ? openDrawer(id, null) : clickedNothing()) });
} catch (error) {
  console.warn("no 3D:", error.name);
  notice("This browser cannot show the 3D cloud (no WebGL). The other tabs work.");
}

function showTooltip(id) {
  const node = id && state.nodes.get(id);
  $("tooltip").hidden = !node;
  if (!node) return;
  setText("tooltip-text", cut(node.content, 160));
  setText("tooltip-facts", `${node.group} · importance ${Math.round(node.importance * 10) / 10} · recalled ${node.retrieve_count}×`);
}

window.addEventListener("pointermove", (event) => {
  const tip = $("tooltip");
  const left = Math.min(event.clientX + 18, window.innerWidth - Math.max(tip.offsetWidth, 200) - 12);
  const top = Math.min(event.clientY + 18, window.innerHeight - Math.max(tip.offsetHeight, 60) - 12);
  tip.style.transform = `translate(${left}px, ${top}px)`;
});

function placeCloud() { // in the middle of what is free
  const open = $("drawer").classList.contains("open");
  const alone = document.body.classList.contains("focus");
  document.body.classList.toggle("reading", open);
  document.body.style.setProperty("--bar", `${$("side").offsetHeight}px`);
  if (!cloud) return;
  if (window.innerWidth < NARROW_PX) cloud.setStage(0, 0, alone ? 0 : $("tools").offsetHeight - $("side").offsetHeight);
  else cloud.setStage(alone ? 0 : $("side").offsetWidth, open ? $("drawer").offsetWidth : 0, alone ? 0 : 56);
}

window.addEventListener("resize", placeCloud);

// ------------------------------------------------------------------ data

function schedule() {
  clearTimeout(state.timer);
  if (!state.expired && !document.hidden) state.timer = setTimeout(poll, POLL_MS);
}

function expire() { // the token is a new one after every start of the service
  state.expired = true;
  online("offline", "link expired");
  notice("This link is no longer valid, because Neuro was restarted. Open it again: tray icon, Open Brain.");
}

async function poll() {
  if (state.expired) return;
  if (state.busy) {
    state.again = true;
    return;
  }
  state.busy = true;
  const actions = state.actions;
  try {
    const answer = await fetch("/brain/data", {
      headers: { Authorization: `Bearer ${state.token}` }, cache: "no-store", signal: AbortSignal.timeout(TIMEOUT_MS),
    });
    if (answer.status === 401) {
      expire();
      return;
    }
    if (!answer.ok) throw new Error(`HTTP ${answer.status}`);
    const data = await answer.json();
    if (actions !== state.actions) return; // from before an action; the next one is on its way
    if (data.error) {
      online("waiting", "memory busy");
      if (!state.data) notice("The memory cannot be read right now. Trying again…");
      return;
    }
    if (cloud) notice("");
    online("online", "online");
    show(data);
  } catch {
    online("offline", "offline");
    if (!state.data) notice("Neuro's service does not answer. Trying again…");
  } finally {
    state.busy = false;
    if (state.again) {
      state.again = false;
      poll();
    } else schedule();
  }
}

document.addEventListener("visibilitychange", () => { // the desktop app never closes the page, it only hides it
  if (document.hidden) {
    clearTimeout(state.timer);
    state.leftAt = Date.now();
    return;
  }
  state.visited = false;
  poll();
});

// Each time that the page comes into view: which memories came since the visit before. Returns them that once, to light them up.
function visit(nodes) {
  for (const id of state.fresh) if (!state.nodes.has(id)) state.fresh.delete(id); // forgotten, or merged into another one
  if (document.hidden) return [];
  let found = [];
  try {
    if (!state.visited) found = newSince(nodes, localStorage.getItem(SEEN_KEY));
    const newest = newestMemory(nodes);
    if (newest) localStorage.setItem(SEEN_KEY, newest);
  } catch {
    // No storage: then nothing counts as new.
  }
  if (!state.visited) { // back after a moment: what was new still is
    const keep = Date.now() - state.leftAt < SAME_VISIT_MS ? state.fresh : [];
    state.fresh = new Set([...keep, ...found]);
  }
  state.visited = true;
  return found;
}

function show(data) {
  state.data = data;
  state.nodes = new Map(data.nodes.map((node) => [node.id, node]));
  state.people = new Map(data.people.map((person) => [person.speaker_id, displayName(person.speaker_id, person.name)]));
  state.colors = new Map(data.groups.map((group) => [group.name, group.color]));
  const changes = diffNodes(state.known, data.nodes);
  state.known = state.nodes;

  setText("stats", statLine(data.stats));
  setText("learned", formatWhen(lastLearned(data)) || "never");
  const fresh = visit(data.nodes);
  setText("updated", updateLine(data, new Date(), state.fresh.size));
  $("updated").hidden = !$("updated").textContent;
  setText("requests", `${data.stats.requests_today} of ${data.stats.requests_limit}`);
  for (const name of ["energy", "mischief"]) {
    const share = Math.round(data.mood[name] * 100);
    draw(name, share, () => [bar(share / 100, `${share} percent`), element("span", `${share}%`)]);
  }
  drawMood(data);
  if (cloud) {
    cloud.setData(data.nodes, data.edges, state.colors, changes.added);
    cloud.recall(changes.retrieved);
    if (fresh.length) setTimeout(() => cloud.recall(fresh), Math.max(900, cloud.settledAt - performance.now())); // once the map has settled
  }
  if (state.selected && !state.nodes.has(state.selected)) closeDrawer(); // merged into another one, or forgotten
  if (state.group && !state.colors.has(state.group)) setGroup(null);
  if (!state.bloomSet) setBloom(Boolean(data.settings?.bloom_default));
  drawGroups();
  drawTimeline();
  search(false);
  drawTexts();
  drawDrawer();
  $("empty").hidden = state.tab !== "mind" || data.nodes.length > 0;
  placeCloud();
}

// ------------------------------------------------------------------ the mood

function shape(tag, attributes) { // a part of the chart. The page's own svg knows the namespace
  const made = document.createElementNS($("mood-lines").namespaceURI, tag);
  for (const [name, value] of Object.entries(attributes)) made.setAttribute(name, value);
  return made;
}

function drawMood(data) { // the colours are in app.css, next to those of the bars
  const lines = moodLines(data.mood_history, $("mood-lines").viewBox.baseVal);
  $("mood").hidden = !lines;
  if (!lines) return;
  const now = Object.keys(lines).map((name) => `${name} ${Math.round(data.mood[name] * 100)} percent`).join(", ");
  $("mood-lines").setAttribute("aria-label", `Mood in the last 24 hours. Now: ${now}.`);
  draw("mood-lines", lines, () => {
    const each = Object.entries(lines);
    return [
      ...each.map(([name, line]) => shape("polyline", { class: name, points: line.map((point) => point.join(",")).join(" ") })),
      ...each.map(([name, line]) => shape("circle", { class: name, cx: line.at(-1)[0], cy: line.at(-1)[1], r: 3 })), // over both lines
    ];
  });
}

// ------------------------------------------------------------------ search

const nameOf = (node) => (state.people.size > 1 ? personName(node.speaker_id) : ""); // else it would match everything
const inGroup = () => [...state.nodes.values()].filter((node) => !state.group || node.group === state.group);

function search(isTyped) { // among the memories of the chosen group, if there is one
  const query = state.query.trim();
  const found = query ? new Set(inGroup().filter((node) => matches(node, query, nameOf(node))).map((node) => node.id)) : null;
  setText("found", found ? (found.size ? `${found.size} found` : "none") : "");
  if (cloud) {
    cloud.setMatches(found);
    if (isTyped && found) cloud.pulse(found);
  }
  drawMemories(found);
}

let typing = 0;
$("search").addEventListener("input", () => {
  state.query = $("search").value;
  clearTimeout(typing);
  typing = setTimeout(() => search(true), 120);
  if (!state.query.trim()) leaveCloseUp();
});

$("search").addEventListener("keydown", (event) => { // Enter: fly to the best match and open it
  if (event.key !== "Enter" || event.isComposing) return;
  clearTimeout(typing);
  search(false);
  const cutoff = cutoffAt(state.range, state.time);
  let id = bestMatch(inGroup().filter((node) => isBefore(node, cutoff)), state.query, nameOf);
  if (!id) {
    id = bestMatch(inGroup(), state.query, nameOf);
    if (!id) return;
    stopReplay();
    setTime(100); // it is newer than what the timeline shows
  }
  state.zoomed = true;
  if (cloud) cloud.flyTo(id);
  openDrawer(id, $("search"));
});

function leaveCloseUp() {
  if (state.zoomed && cloud) cloud.flyHome();
  state.zoomed = false;
}

function clearSearch() {
  clearTimeout(typing);
  $("search").value = state.query = "";
  search(false);
  leaveCloseUp();
}

// ------------------------------------------------------------------ tabs

function drawMemories(found) {
  const age = (node) => Date.parse(node.created || "") || 0;
  const nodes = inGroup().filter((node) => !found || found.has(node.id)).sort((a, b) => age(b) - age(a));
  const signature = [new Date().toDateString(), nodes, [...state.colors], state.people.size, [...state.fresh]];
  draw("memory-list", signature, () => nodes.map((node) => {
    const facts = element("span", undefined, "facts");
    if (state.people.size > 1) facts.append(element("span", personName(node.speaker_id)));
    facts.append(
      groupTag(node.group), importanceBar(node.importance), element("span", `recalled ${node.retrieve_count}×`),
      element("span", node.last_retrieved ? `last used ${formatWhen(node.last_retrieved)}` : "never used"),
    );
    const item = row(node, 200, facts);
    if (state.fresh.has(node.id)) item.querySelector(".text").append(" ", element("span", "new", "fresh")); // since the last visit
    return item;
  }));
  markRows();
  $("memory-none").hidden = nodes.length > 0;
  setText("memory-none", found ? "Nothing matches." : "No memories yet. Chat with Neuro, and what she learns appears here.");
}

function row(node, limit, below) {
  const item = element("li");
  const button = element("button");
  button.type = "button";
  button.dataset.node = node.id;
  button.append(element("span", cut(node.content, limit), "text"), below);
  item.append(button);
  return item;
}

function markRows() {
  for (const button of $("memory-list").querySelectorAll("button")) {
    button.setAttribute("aria-current", String(button.dataset.node === state.selected));
  }
}

function timed(iso, ...rest) {
  const item = element("li");
  const time = element("time", formatWhen(iso));
  time.dateTime = iso;
  item.append(time, ...rest);
  return item;
}

function drawTexts() {
  const data = state.data;
  const today = new Date().toDateString(); // times of today are written without the day
  const notes = data.notes_to_self.split("\n").map((line) => line.replace(/^\s*[-*]\s+/, "").trim()).filter(Boolean);
  draw("notes", notes, () => (notes.length ? notes.map((line) => element("li", line)) : nothing("li", "None yet.")));
  const perPerson = (id, entries, texts) => draw(id, entries, () => (entries.length ? entries.flatMap((entry) => {
    const who = element("dt", displayName(entry.speaker_id, entry.name));
    return [who, ...texts(entry).map((text) => element("dd", text))];
  }) : nothing("dd", "None yet.")));
  perPerson("relationships", data.relationships, (entry) => [entry.note]);
  perPerson("curiosity", data.curiosity, (entry) => entry.questions);
  draw("consolidations", [today, data.consolidation_history], () => (data.consolidation_history.length
    ? data.consolidation_history.map((entry) => timed(entry.ts, element("span", entry.summary, "wide"))) : nothing("li", "None yet.")));
  draw("events", [today, data.recent_events], () => (data.recent_events.length ? data.recent_events.map((event) => {
    const detail = element(event.node_id ? "button" : "span", event.detail, "detail");
    if (event.node_id) {
      detail.type = "button";
      detail.dataset.node = event.node_id;
    }
    return timed(event.ts, element("span", EVENT_NAMES[event.type] || event.type, "kind"), detail);
  }) : nothing("li", "Nothing yet.")));
  draw("diary", data.diary_entries, () => (data.diary_entries.length ? data.diary_entries.map((entry) => {
    const item = element("li");
    item.append(element("time", entry.date), element("span", entry.text, "wide"));
    return item;
  }) : nothing("li", "No entries yet.")));
}

function openTab(name) {
  state.tab = name;
  document.body.dataset.tab = name;
  for (const button of document.querySelectorAll("nav button")) {
    if (button.dataset.tab === name) button.setAttribute("aria-current", "page");
    else button.removeAttribute("aria-current");
  }
  for (const id of ["memories", "learnings", "activity"]) $(id).hidden = id !== name;
  $("panel").hidden = name === "mind";
  $("panel").scrollTop = 0;
  $("empty").hidden = name !== "mind" || !state.data || state.data.nodes.length > 0;
  if (cloud) cloud.setShown(name === "mind");
  placeCloud();
}

document.querySelector("nav").addEventListener("click", (event) => {
  if (event.target.dataset.tab) openTab(event.target.dataset.tab);
});

// ------------------------------------------------------------------ the drawer

function openDrawer(id, opener) {
  if (!state.nodes.has(id)) return;
  const drawer = $("drawer");
  if (!drawer.classList.contains("open")) state.opener = opener;
  if (id !== state.selected) confirmForget(false);
  state.selected = id;
  if (cloud) {
    cloud.setSelected(id);
    cloud.pulse([id]);
  }
  drawer.inert = false;
  drawer.classList.add("open");
  drawer.scrollTop = 0;
  drawDrawer();
  markRows();
  placeCloud();
  drawer.focus({ preventScroll: true });
}

function closeDrawer() {
  const drawer = $("drawer");
  if (!drawer.classList.contains("open")) return;
  const hadFocus = drawer.contains(document.activeElement);
  drawer.classList.remove("open");
  drawer.inert = true;
  confirmForget(false);
  state.selected = null;
  if (cloud) cloud.setSelected(null);
  markRows();
  placeCloud();
  if (hadFocus && state.opener?.isConnected) state.opener.focus({ preventScroll: true });
  state.opener = null;
}

function drawDrawer() {
  const node = state.selected && state.nodes.get(state.selected);
  if (!node) return;
  setText("detail-content", node.content);
  draw("detail-group", [node.group, state.colors.get(node.group)], () => [groupTag(node.group)]);
  const importance = element("dd");
  importance.append(importanceBar(node.importance), element("span", String(Math.round(node.importance * 10) / 10)));
  const fields = [
    ["Importance", importance], ["Recalled", element("dd", plural(node.retrieve_count, "time", "times"))],
    ["Last used", element("dd", formatWhen(node.last_retrieved) || "never")], ["Created", element("dd", formatWhen(node.created) || "unknown")],
  ];
  if (state.people.size > 1) fields.push(["From", element("dd", personName(node.speaker_id))]);
  const signature = [new Date().toDateString(), node, state.people.size];
  draw("detail-fields", signature, () => fields.flatMap(([name, value]) => [element("dt", name), value]));
  drawActions(node);
  $("detail-topics").hidden = !node.topics.length;
  $("detail-topics").replaceChildren(...node.topics.map((topic) => element("li", topic)));
  const others = related(node.id, state.data.edges, state.nodes);
  $("detail-related-title").hidden = !others.length;
  draw("detail-related", [node.id, others], () => others.map(({ node: other, how }) => row(other, 80, element("span", how, "facts"))));
}

// ------------------------------------------------------------------ what the owner can do to a memory

function drawActions(node) {
  $("actions").hidden = !state.data.settings?.actions_enabled;
  const isPinned = node.topics.includes("pinned");
  setText("action-pin", isPinned ? "Pinned" : "Pin");
  $("action-pin").setAttribute("aria-disabled", String(isPinned)); // not `disabled`: that would lose the keyboard focus
  $("action-boost").setAttribute("aria-disabled", String(node.importance >= 5));
}

function confirmForget(on) {
  if (state.confirming === on) return;
  const hadFocus = $("actions").contains(document.activeElement);
  state.confirming = on;
  $("actions-all").hidden = on;
  $("actions-confirm").hidden = !on;
  if (hadFocus) $(on ? "confirm-no" : "action-forget").focus({ preventScroll: true });
}

async function act(action, id) {
  if (state.acting || state.expired) return;
  state.acting = true;
  try {
    const answer = await fetch("/brain/action", {
      method: "POST", headers: { Authorization: `Bearer ${state.token}`, "Content-Type": "application/json" },
      body: JSON.stringify({ action, node_id: id }), signal: AbortSignal.timeout(TIMEOUT_MS),
    });
    if (answer.status === 401) {
      expire();
      toast("Not done: this link has expired.");
      return;
    }
    if (answer.ok) {
      if (action === "forget" && state.selected === id) closeDrawer();
      toast(DONE[action], undoFor(action, id, true));
    } else {
      const { error } = await answer.json().catch(() => ({}));
      toast(NOT_DONE[error] || "Not done. Try again in a moment.", undoFor(action, id, false, NOT_DONE[error]));
    }
  } catch {
    toast("No answer from Neuro. It may not have been done.", undoFor(action, id, false)); // the page shows what is true after the next poll
  } finally {
    state.acting = false;
    state.actions += 1;
    poll();
  }
}

for (const action of ["pin", "boost"]) {
  $(`action-${action}`).addEventListener("click", (event) => {
    if (event.currentTarget.getAttribute("aria-disabled") !== "true") act(action, state.selected);
  });
}
$("action-forget").addEventListener("click", () => confirmForget(true));
$("confirm-no").addEventListener("click", () => confirmForget(false));
$("confirm-yes").addEventListener("click", () => act("forget", state.selected));

let toasting = 0;
let undoId = null;

function toast(text, undo = null) { // `undo`: the memory that can be brought back
  undoId = undo;
  setText("toast-text", text);
  $("toast-undo").hidden = !undo;
  $("toast").classList.add("open");
  if (undo) $("toast-undo").focus({ preventScroll: true }); // the button that was used is gone with the drawer
  clearTimeout(toasting);
  toasting = setTimeout(hideToast, undo ? UNDO_MS : TOAST_MS);
}

function hideToast() {
  if ($("toast").matches(":hover") || $("toast-undo").matches(":focus-visible")) { // somebody is about to use it
    toasting = setTimeout(hideToast, 1000);
    return;
  }
  $("toast").classList.remove("open");
  setText("toast-text", ""); // so that the same words are read out again the next time
  undoId = null;
}

$("toast-undo").addEventListener("click", () => {
  if (!undoId) return;
  const id = undoId;
  $("toast-undo").blur();
  act("restore", id);
});

$("close").addEventListener("click", closeDrawer);

function clickedNothing() { // an empty place in the cloud. On a touch screen this is the way out of focus mode
  if ($("drawer").classList.contains("open")) closeDrawer();
  else if (document.body.classList.contains("focus") && window.matchMedia("(hover: none)").matches) setFocus(false);
}

document.addEventListener("click", (event) => {
  const path = event.composedPath(); // as it was at the click: what was clicked may be gone from the page by now
  const opener = path.find((part) => part.dataset?.node);
  const group = path.find((part) => part.dataset?.group);
  if (opener) openDrawer(opener.dataset.node, opener);
  else if (group) setGroup(group.dataset.group === state.group ? null : group.dataset.group);
  else if (!["drawer", "cloud", "tools", "toast"].some((id) => path.includes($(id)))) closeDrawer();
});

// ------------------------------------------------------------------ the groups

function drawGroups() { // which colour is what; a click shows only that one
  const { groups } = state.data;
  $("topics").hidden = groups.length < 2;
  draw("groups", [groups, state.group], () => groups.map(({ name, count }) => {
    const item = element("li");
    const button = element("button");
    button.type = "button";
    button.dataset.group = name;
    button.setAttribute("aria-pressed", String(name === state.group));
    button.append(groupDot(name), element("span", name), element("span", String(count), "count"));
    item.append(button);
    return item;
  }));
}

function setGroup(name) { // null = all of them
  if (state.group === name) return;
  state.group = name;
  state.zoomed = false; // the camera goes to the group, or back
  if (cloud) cloud.setGroup(name);
  search(false);
  drawGroups();
}

// ------------------------------------------------------------------ the timeline

function drawTimeline() {
  state.range = timeRange(state.nodes.values());
  $("timeline").hidden = !state.range || state.range.from === state.range.to; // one moment only: nothing to choose
  setTime(state.time);
}

function setTime(value) {
  state.time = value;
  const cutoff = cutoffAt(state.range, value);
  const text = cutoff === Infinity ? "now" : formatWhen(new Date(cutoff).toISOString());
  if (Number($("time").value) !== value) $("time").value = value;
  setText("time-text", text);
  $("time").setAttribute("aria-valuetext", text);
  if (cloud) cloud.setCutoff(cutoff);
}

$("time").addEventListener("input", () => {
  stopReplay();
  setTime(Number($("time").value));
});

let replaying = 0; // the next frame of the replay; 0 = none is running

function stopReplay() { // stays at that moment, as if the slider had been dragged there
  cancelAnimationFrame(replaying);
  replaying = 0;
  setText("replay", "Replay");
}

function replay() {
  const times = memoryTimes(state.nodes.values());
  const length = replayMs(times.length);
  const shown = new Set();
  let start = null;
  const frame = (now) => {
    start ??= now;
    const share = (now - start) / length;
    setTime(replayValue(times, share));
    const cutoff = cutoffAt(state.range, state.time);
    const came = [...state.nodes.values()].filter((node) => !shown.has(node.id) && isBefore(node, cutoff)).map((node) => node.id);
    for (const id of came) shown.add(id);
    if (cloud && came.length) cloud.recall(came); // each lights up as it comes
    if (share < 1) replaying = requestAnimationFrame(frame);
    else stopReplay();
  };
  setText("replay", "Stop");
  replaying = requestAnimationFrame(frame);
}

$("replay").addEventListener("click", () => (replaying ? stopReplay() : replay()));

// ------------------------------------------------------------------ the view: buttons and keys

const ZOOM_STEP = 1.25;
const TURN_PX = 40; // an arrow key turns the map as far as a drag of this many pixels

function resetView() {
  if (state.group) setGroup(null);
  state.zoomed = false;
  if (cloud) cloud.reset();
}

$("zoom-in").addEventListener("click", () => cloud?.step(1 / ZOOM_STEP));
$("zoom-out").addEventListener("click", () => cloud?.step(ZOOM_STEP));
$("reset").addEventListener("click", resetView);

$("cloud").addEventListener("keydown", (event) => {
  if (!cloud || event.ctrlKey || event.metaKey || event.altKey) return;
  const keys = {
    ArrowLeft: () => cloud.turn(TURN_PX, 0), ArrowRight: () => cloud.turn(-TURN_PX, 0), ArrowUp: () => cloud.turn(0, TURN_PX),
    ArrowDown: () => cloud.turn(0, -TURN_PX), "+": () => cloud.step(1 / ZOOM_STEP), "=": () => cloud.step(1 / ZOOM_STEP),
    "-": () => cloud.step(ZOOM_STEP), 0: resetView,
  };
  if (!keys[event.key]) return;
  event.preventDefault();
  keys[event.key]();
});

$("toggle-labels").addEventListener("click", () => {
  const on = $("toggle-labels").getAttribute("aria-pressed") !== "true";
  $("toggle-labels").setAttribute("aria-pressed", String(on));
  if (cloud) cloud.setLabels(on);
});

function setBloom(on) {
  state.bloomSet = true;
  $("toggle-bloom").setAttribute("aria-pressed", String(on));
  if (cloud) cloud.setGlow(on);
}

$("toggle-bloom").addEventListener("click", () => setBloom($("toggle-bloom").getAttribute("aria-pressed") !== "true"));

function setFocus(on) {
  if (on && state.tab !== "mind") openTab("mind");
  document.body.classList.toggle("focus", on);
  $("toggle-focus").setAttribute("aria-pressed", String(on));
  placeCloud();
  if (!on) requestAnimationFrame(() => $("toggle-focus").focus({ preventScroll: true })); // it is visible again by then
}

$("toggle-focus").addEventListener("click", () => setFocus(true));

document.addEventListener("keydown", (event) => {
  if (event.key !== "Escape") return;
  const layer = topLayer({
    confirming: state.confirming, zoomed: state.zoomed, drawer: $("drawer").classList.contains("open"),
    focus: document.body.classList.contains("focus"), group: state.group, query: state.query, timeline: state.time < 100,
  });
  if (layer === "confirming") confirmForget(false);
  else if (layer === "zoomed") { // back to how it was before Enter, in one go
    closeDrawer();
    clearSearch();
  } else if (layer === "drawer") closeDrawer();
  else if (layer === "focus") setFocus(false);
  else if (layer === "group") setGroup(null);
  else if (layer === "query") clearSearch();
  else if (layer === "timeline") {
    stopReplay();
    setTime(100);
  }
});

// ------------------------------------------------------------------ the hint, once per visit

const hideTips = () => $("tips").classList.add("gone");
setTimeout(hideTips, 15000);
window.addEventListener("pointerdown", hideTips, { once: true });

// ------------------------------------------------------------------ start

placeCloud();
state.token = readToken();
if (state.token) poll();
else {
  online("offline", "no access");
  notice("Open this page from the tray icon: Open Brain.");
}
