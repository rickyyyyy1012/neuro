// The page around the map: polling, tabs, search, and the sheets at the right. Fact texts come from Discord guests and a model: they
// are only ever set as text. The panel "Customize" is in studio.js, the recap in recap.js, the map in cloud.js.
import { Cloud } from "./cloud.js";
import { $, draw, element, nothing, setText } from "./dom.js";
import {
  PERIODS, bestMatch, clamp, colorOf, cut, cutoffAt, diffNodes, displayName, formatWhen, groupMeant, isBefore, lastLearned, matches, memoryTimes, moodLines,
  newestMemory, newSince, plural, reasons, related, replayMs, replayValue, shownName, statLine, timeRange, topLayer, undoFor, updateLine, withPart,
} from "./logic.mjs";
import { Recap, recordFormat } from "./recap.js";
import { View, makeStudio } from "./studio.js";

const POLL_MS = 5000;
const TIMEOUT_MS = 10000;
const TOKEN_KEY = "neuro-brain-token";
const SEEN_KEY = "neuro-brain-seen"; // when the newest memory of the last visit came
const SAME_VISIT_MS = 10 * 60 * 1000;
const TOAST_MS = 4000;
const UNDO_MS = 12000;
const MAX_GROUPS_SHOWN = 6; // the service shows no more by name; the rest is "other"
const DONE = { edit: "Saved.", pin: "Pinned.", boost: "Boosted.", forget: "Forgotten.", restore: "Remembered again." };
const NOT_DONE = {
  actions_disabled: "Changes are turned off in Neuro's settings.",
  not_found: "This memory has already changed.",
  database_too_old: "The memory's database is too old for this.",
  already_known: "She already remembers exactly this.",
  bad_content: "There is nothing to remember in that.",
  bad_group: "That name cannot be a group.",
  memory_unavailable: "Her memory is not available right now.",
};
const NARROW_PX = 820; // as in app.css
const EVENT_NAMES = { new_fact: "learned", retrieval: "recalled", consolidation: "consolidated", diary: "diary" };

const state = {
  token: "", timer: 0, busy: false, again: false, expired: false,
  acting: false, actions: 0, confirming: false, editing: false, // actions: how many were done, to know an answer from before one
  group: null, range: null, time: 100,
  sheet: null, period: "week", // sheet: which one is open at the right: "drawer" (a memory), "studio", "why" or "recap"
  why: null, whySeen: null, backToWhy: false, // why: the reply that is explained; whySeen: the last one that was clicked in the app
  visited: false, leftAt: 0, fresh: new Set(), // fresh: the ids of what came since the last visit
  data: null, nodes: new Map(), people: new Map(), colors: new Map(), known: null,
  tab: "mind", query: "", zoomed: false, selected: null, opener: null,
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

function notice(text) {
  setText("notice", text);
  $("notice").hidden = !text;
}

function online(name, text) {
  $("online").dataset.state = name;
  setText("online-text", text);
}

const look = () => view.now.look;
const groupShown = (name) => shownName(look(), name);

// One request, or an Error with the service's own code as its message, "" without one.
async function ask(method, path, body) {
  const answer = await fetch(path, {
    method, headers: { Authorization: `Bearer ${state.token}`, ...(body && { "Content-Type": "application/json" }) },
    body: body && JSON.stringify(body), cache: "no-store", signal: AbortSignal.timeout(TIMEOUT_MS),
  });
  if (answer.status === 401) expire();
  const data = await answer.json().catch(() => ({}));
  if (!answer.ok) throw Object.assign(new Error(data.error || ""), { status: answer.status });
  return data;
}

const personName = (speakerId) => state.people.get(speakerId) || displayName(speakerId, "");

function groupDot(name) {
  const dot = element("span", undefined, "dot");
  dot.style.setProperty("--dot", state.colors.get(name) || "");
  return dot;
}

function groupTag(name) {
  const tag = element("span", undefined, "tag");
  tag.append(groupDot(name), element("span", groupShown(name)));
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

// ------------------------------------------------------------------ the cloud

let cloud = null;
try {
  cloud = new Cloud($("cloud"), $("labels"), {
    onHover: showTooltip, onSelect: (id) => (id ? openDrawer(id, null) : clickedNothing()),
    onArrange: (mode, moved) => view.change({ places: { ...view.now.places, [mode]: { ...view.now.places[mode], ...moved } } }),
  });
} catch (error) {
  console.warn("no 3D:", error.name);
  notice("This browser cannot show the 3D cloud (no WebGL). The other tabs work.");
}

function showTooltip(id) {
  const node = id && state.nodes.get(id);
  $("tooltip").hidden = !node;
  if (!node) return;
  setText("tooltip-text", cut(node.content, 160));
  setText("tooltip-facts", `${groupShown(node.group)} · importance ${Math.round(node.importance * 10) / 10} · recalled ${node.retrieve_count}×`);
}

window.addEventListener("pointermove", (event) => {
  const tip = $("tooltip");
  const left = Math.min(event.clientX + 18, window.innerWidth - Math.max(tip.offsetWidth, 200) - 12);
  const top = Math.min(event.clientY + 18, window.innerHeight - Math.max(tip.offsetHeight, 60) - 12);
  tip.style.transform = `translate(${left}px, ${top}px)`;
});

function placeCloud() { // in the middle of what is free
  const open = state.sheet !== null;
  const alone = document.body.classList.contains("focus");
  document.body.classList.toggle("reading", open);
  document.body.style.setProperty("--bar", `${$("side").offsetHeight}px`);
  if (!cloud) return;
  if (document.body.classList.contains("filming")) cloud.setStage(0, 0.2 * window.innerWidth, 0.12 * window.innerHeight); // room for the words
  else if (window.innerWidth < NARROW_PX) cloud.setStage(0, 0, alone ? 0 : $("tools").offsetHeight - $("side").offsetHeight);
  else cloud.setStage(alone ? 0 : $("side").offsetWidth, open ? $(state.sheet).offsetWidth : 0, alone ? 0 : 56);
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
    const data = await ask("GET", "/brain/data");
    if (actions !== state.actions) return; // from before an action; the next one is on its way
    if (data.error) {
      online("waiting", "memory busy");
      if (!state.data) notice("The memory cannot be read right now. Trying again…");
      return;
    }
    if (cloud) notice("");
    online("online", "online");
    await view.follow(data.view_revision).catch(() => {}); // in use just then: the next poll asks again
    show(data);
  } catch {
    if (state.expired) return;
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

// The look, the places, or 2D and 3D have changed: here, or in another window.
function showView({ flat, places }) {
  $("toggle-flat").setAttribute("aria-pressed", String(flat));
  cloud?.setLook(look());
  cloud?.arrange(places, flat);
  if (state.data) showLook();
}

function showLook() { // everything that the look decides, with the data that is there
  const { data } = state;
  state.colors = new Map(data.groups.map((group) => [group.name, colorOf(look(), group)]));
  const labels = look().labels_on ?? true;
  const glow = look().glow_on ?? Boolean(data.settings?.bloom_default);
  $("toggle-labels").setAttribute("aria-pressed", String(labels));
  $("toggle-bloom").setAttribute("aria-pressed", String(glow));
  if (cloud) {
    cloud.setLabels(labels);
    cloud.setGlow(glow);
    cloud.setData(data.nodes, data.edges, state.colors, state.added);
    state.added = [];
  }
  drawGroups();
  drawStudio();
  search(false);
  drawDrawer();
}

function show(data) {
  state.data = data;
  state.nodes = new Map(data.nodes.map((node) => [node.id, node]));
  state.people = new Map(data.people.map((person) => [person.speaker_id, displayName(person.speaker_id, person.name)]));
  const changes = diffNodes(state.known, data.nodes);
  state.known = state.nodes;
  state.added = changes.added;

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
  if (state.group && !data.groups.some((group) => group.name === state.group)) setGroup(null);
  showLook();
  if (cloud) {
    cloud.recall(changes.retrieved);
    if (fresh.length) setTimeout(() => cloud.recall(fresh), Math.max(900, cloud.settledAt - performance.now())); // once the map has settled
  }
  if (state.selected && !state.nodes.has(state.selected)) closeDrawer(); // merged into another one, or forgotten
  if (!recap.playing) drawTimeline();
  drawTexts();
  drawReplies();
  if (state.sheet === "recap") drawRecap();
  if (data.clicked_reply && data.clicked_reply.id !== state.whySeen) { // in the app, which then opened this page
    state.whySeen = data.clicked_reply.id;
    explain(data.clicked_reply, null);
  }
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

const nameOf = (node) => [state.people.size > 1 && personName(node.speaker_id), groupShown(node.group)].filter(Boolean).join("\n"); // else it would match everything
const inGroup = () => [...state.nodes.values()].filter((node) => !state.group || node.group === state.group);

function search(isTyped) { // among the memories of the chosen group, if there is one
  const query = state.query.trim();
  const found = query ? new Set(inGroup().filter((node) => matches(node, query, nameOf(node))).map((node) => node.id)) : null;
  setText("found", found ? (found.size ? `${found.size} found` : "none") : "");
  if (cloud) {
    const { why } = state;
    cloud.setMatches(why ? new Set([...why.found, ...why.always]) : found); // only the memories behind a reply, while one is explained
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
  const signature = [new Date().toDateString(), nodes, [...state.colors], look().names, state.people.size, [...state.fresh]];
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

// ------------------------------------------------------------------ why she said that

function drawReplies() {
  const { replies } = state.data;
  draw("replies", [new Date().toDateString(), replies], () => (replies.length ? replies.map((reply) => {
    const item = element("li");
    const button = element("button");
    button.type = "button";
    button.dataset.key = reply.ts;
    const count = reply.found.length;
    const facts = element("span", undefined, "facts");
    facts.append(element("span", formatWhen(reply.ts)), element("span", count ? `remembered ${plural(count, "thing", "things")}` : "nothing special came to mind"));
    button.append(element("span", cut(reply.reply, 160), "text"), facts);
    button.addEventListener("click", () => explain(reply, button));
    item.append(button);
    return item;
  }) : nothing("li", "None yet. The next reply that she needs a memory for appears here.")));
}

function explain(reply, opener) { // the memories behind it light up, and the others step back
  const { found, always, gone } = reasons(reply, state.nodes);
  state.why = { found, always };
  state.backToWhy = false;
  if (state.tab !== "mind") openTab("mind");
  if (state.group) setGroup(null);
  stopReplay();
  setTime(100);
  setText("why-asked", reply.asked ? `You said: “${reply.asked}”` : "");
  $("why-asked").hidden = !reply.asked;
  setText("why-reply", reply.reply);
  for (const [part, ids] of Object.entries({ found, always })) {
    $(`why-${part}-part`).hidden = !ids.length;
    draw(`why-${part}`, [reply.ts, ids], () => ids.map((id) => row(state.nodes.get(id), 120, groupTag(state.nodes.get(id).group))));
  }
  setText("why-gone", gone ? `${plural(gone, "more memory", "more memories")} from back then ${gone === 1 ? "is" : "are"} not on the map now: forgotten, or merged into another one.` : "");
  $("why-gone").hidden = !gone;
  openSheet("why", opener);
  search(false);
  if (!cloud) return;
  cloud.flyToAll([...found, ...always]);
  cloud.recall(found.length ? found : always);
}

// ------------------------------------------------------------------ the sheets at the right, one at a time

function openSheet(name, opener) {
  if (state.sheet === null) state.opener = opener;
  else if (state.sheet !== name) hideSheet();
  state.sheet = name;
  const sheet = $(name);
  sheet.inert = false;
  sheet.classList.add("open");
  sheet.scrollTop = 0;
  placeCloud();
  sheet.focus({ preventScroll: true });
}

function hideSheet() {
  const sheet = $(state.sheet);
  sheet.classList.remove("open");
  sheet.inert = true;
  if (state.sheet === "drawer") {
    confirmForget(false);
    edit(false);
    state.selected = null;
    if (cloud) cloud.setSelected(null);
    markRows();
  }
  $("open-studio").setAttribute("aria-pressed", "false");
  state.sheet = null;
}

function closeSheet() {
  if (state.sheet === null) return;
  const hadFocus = $(state.sheet).contains(document.activeElement);
  const back = state.sheet === "drawer" && state.backToWhy; // it was opened from the list of a reply's memories
  hideSheet();
  state.backToWhy = false;
  if (back) {
    openSheet("why", state.opener);
    return;
  }
  if (state.why) {
    state.why = null;
    search(false);
    if (cloud) cloud.flyHome();
  }
  placeCloud();
  if (hadFocus && state.opener?.isConnected) state.opener.focus({ preventScroll: true });
  state.opener = null;
}

for (const button of document.querySelectorAll("[data-close]")) button.addEventListener("click", closeSheet);

// ------------------------------------------------------------------ the tabs

function openTab(name) {
  if (name !== "mind" && state.sheet !== null && state.sheet !== "drawer") closeSheet(); // the others are about the map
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
  if (id !== state.selected) {
    confirmForget(false);
    edit(false);
  }
  const fromWhy = state.sheet === "why" || (state.sheet === "drawer" && state.backToWhy);
  openSheet("drawer", opener);
  state.backToWhy = fromWhy;
  state.selected = id;
  if (cloud) {
    cloud.setSelected(id);
    cloud.pulse([id]);
  }
  drawDrawer();
  markRows();
}

function closeDrawer() {
  if (state.sheet === "drawer") closeSheet();
}

function drawDrawer() {
  const node = state.selected && state.nodes.get(state.selected);
  if (!node) return;
  setText("detail-content", node.content);
  draw("detail-group", [groupShown(node.group), state.colors.get(node.group)], () => [groupTag(node.group)]);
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

// The form for another wording or group. What is in it stays while the page polls.
function edit(on) {
  if (state.editing === on) return;
  const node = state.nodes.get(state.selected);
  if (on && !node) return;
  const hadFocus = $("edit").contains(document.activeElement);
  state.editing = on;
  $("edit").hidden = !on;
  $("detail-content").hidden = $("actions").hidden = on;
  if (on) {
    $("edit-content").value = node.content;
    $("edit-group").value = groupShown(node.group);
    draw("edit-groups", state.data.groups.map((group) => groupShown(group.name)), () => state.data.groups.map((group) => {
      const option = element("option");
      option.value = groupShown(group.name);
      return option;
    }));
    $("edit-content").focus({ preventScroll: true });
  } else {
    if (node) drawActions(node);
    if (hadFocus) $("action-edit").focus({ preventScroll: true });
  }
}

$("action-edit").addEventListener("click", () => edit(true));
$("edit-cancel").addEventListener("click", () => edit(false));
$("edit-content").addEventListener("keydown", (event) => { // a memory is one line, so Enter is free
  if (event.key !== "Enter" || event.isComposing) return;
  event.preventDefault();
  $("edit").requestSubmit();
});
$("edit").addEventListener("submit", async (event) => {
  event.preventDefault();
  const node = state.nodes.get(state.selected);
  if (!node) return;
  const names = state.data.groups.map((group) => group.name);
  const group = groupMeant($("edit-group").value, names, look());
  const before = { content: node.content, category: node.category };
  const after = { content: $("edit-content").value, category: group === node.group ? node.category : group || null };
  if (after.content.trim() === before.content && after.category === before.category) {
    edit(false);
    return;
  }
  const isCrowded = group && !names.includes(group) && names.filter((name) => name !== "other").length >= MAX_GROUPS_SHOWN;
  if (await act("edit", node.id, after, before)) {
    if (state.selected === node.id) edit(false);
    if (isCrowded) toast("Saved. The map shows six groups by name, so this one is under “other”.", () => act("edit", node.id, before, after));
  }
});

// `more`: what an edit changes; `before`: what it was, for its undo. True if it was done.
async function act(action, id, more = {}, before = null) {
  if (state.acting || state.expired) return false;
  state.acting = true;
  const restore = (id_) => id_ && (() => act("restore", id_));
  try {
    await ask("POST", "/brain/action", { action, node_id: id, ...more });
    if (action === "forget" && state.selected === id) closeDrawer();
    toast(DONE[action], before ? () => act("edit", id, before) : restore(undoFor(action, id, true)));
    return true;
  } catch (error) {
    if (state.expired) toast("Not done: this link has expired.");
    else if (error.status) toast(NOT_DONE[error.message] || "Not done. Try again in a moment.", restore(undoFor(action, id, false, NOT_DONE[error.message])));
    else toast("No answer from Neuro. It may not have been done.", restore(undoFor(action, id, false))); // the page shows what is true after the next poll
    return false;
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
let undoing = null;

function toast(text, undo = null) { // `undo`: what its button does, if there is one
  undoing = undo;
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
  dropToast();
}

function dropToast() {
  clearTimeout(toasting);
  $("toast").classList.remove("open");
  setText("toast-text", ""); // so that the same words are read out again the next time
  undoing = null;
}

$("toast-undo").addEventListener("click", () => {
  if (!undoing) return;
  const undo = undoing;
  $("toast-undo").blur();
  dropToast();
  undo();
});

function clickedNothing() { // an empty place in the cloud. On a touch screen this is the way out of focus mode
  if (state.sheet === "drawer" || state.sheet === "why") closeSheet();
  else if (document.body.classList.contains("focus") && window.matchMedia("(hover: none)").matches) setFocus(false);
}

document.addEventListener("click", (event) => {
  const path = event.composedPath(); // as it was at the click: what was clicked may be gone from the page by now
  const opener = path.find((part) => part.dataset?.node);
  const group = path.find((part) => part.dataset?.group);
  if (opener) openDrawer(opener.dataset.node, opener);
  else if (group) setGroup(group.dataset.group === state.group ? null : group.dataset.group);
  else if (!["drawer", "why", "cloud", "tools", "toast", "replies"].some((id) => path.includes($(id)))) closeDrawer();
});

// ------------------------------------------------------------------ the groups

function drawGroups() { // which colour is what; a click shows only that one
  const { groups } = state.data;
  $("topics").hidden = groups.length < 2;
  draw("groups", [groups, look().names, [...state.colors], state.group], () => groups.map(({ name, count }) => {
    const item = element("li");
    const button = element("button");
    button.type = "button";
    button.dataset.group = name;
    button.setAttribute("aria-pressed", String(name === state.group));
    button.append(groupDot(name), element("span", groupShown(name)), element("span", String(count), "count"));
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
  recap.stop();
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

const isPressed = (id) => $(id).getAttribute("aria-pressed") === "true";
$("toggle-labels").addEventListener("click", () => view.change({ look: withPart(look(), "labels_on", !isPressed("toggle-labels"), true) }));
$("toggle-bloom").addEventListener("click", () => {
  view.change({ look: withPart(look(), "glow_on", !isPressed("toggle-bloom"), Boolean(state.data?.settings?.bloom_default)) });
});
$("toggle-flat").addEventListener("click", () => {
  state.zoomed = false;
  view.change({ flat: !view.now.flat });
});
$("open-studio").addEventListener("click", () => {
  if (state.sheet === "studio") closeSheet();
  else {
    openSheet("studio", $("open-studio"));
    $("open-studio").setAttribute("aria-pressed", "true");
  }
});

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
  if (recap.playing) {
    recap.stop();
    return;
  }
  if (state.editing) {
    edit(false);
    return;
  }
  const layer = topLayer({
    confirming: state.confirming, zoomed: state.zoomed, drawer: state.sheet !== null,
    focus: document.body.classList.contains("focus"), group: state.group, query: state.query, timeline: state.time < 100,
  });
  if (layer === "confirming") confirmForget(false);
  else if (layer === "zoomed") { // back to how it was before Enter, in one go
    closeDrawer();
    clearSearch();
  } else if (layer === "drawer") closeSheet();
  else if (layer === "focus") setFocus(false);
  else if (layer === "group") setGroup(null);
  else if (layer === "query") clearSearch();
  else if (layer === "timeline") {
    stopReplay();
    setTime(100);
  }
});

// ------------------------------------------------------------------ the recap

function drawRecap() {
  const { came } = recap.plan(state.period);
  draw("periods", state.period, () => Object.entries(PERIODS).map(([period, { days }]) => {
    const item = element("li");
    const button = element("button", days === 365 ? "Last 12 months" : `Last ${days} days`);
    button.type = "button";
    button.dataset.key = period;
    button.setAttribute("aria-pressed", String(period === state.period));
    button.addEventListener("click", () => {
      state.period = period;
      drawRecap();
    });
    item.append(button);
    return item;
  }));
  setText("recap-found", came.length ? `${plural(came.length, "new memory", "new memories")} in that time.` : "Nothing new in that time.");
  $("recap-play").disabled = !came.length || !cloud;
  $("recap-video").disabled = !came.length || !cloud || !recordFormat();
  setText("recap-note", cloud && !recordFormat() ? "This browser cannot record a video." : "While a video is recorded, keep this page in view. Esc stops it.");
}

const playRecap = (asVideo) => {
  const options = { period: state.period, withNames: $("recap-names").checked, asVideo };
  closeSheet();
  recap.play(options);
};
$("open-recap").addEventListener("click", () => {
  if (state.sheet === "recap") {
    closeSheet();
    return;
  }
  drawRecap();
  openSheet("recap", $("open-recap"));
});
$("recap-play").addEventListener("click", () => playRecap(false));
$("recap-video").addEventListener("click", () => playRecap(true));

// ------------------------------------------------------------------ the hint, once per visit

const hideTips = () => $("tips").classList.add("gone");
setTimeout(hideTips, 15000);
window.addEventListener("pointerdown", hideTips, { once: true });

// ------------------------------------------------------------------ start

const view = new View(ask, showView, toast);
const drawStudio = makeStudio(view, { groupsNow: () => state.data?.groups ?? [], toast });
const recap = new Recap({
  cloud, toast, nodes: () => state.data?.nodes ?? [], groups: () => state.data?.groups ?? [], colors: () => state.colors, look,
  begin: () => {
    stopReplay();
    if (state.group) setGroup(null);
    clearSearch();
    document.body.classList.add("filming");
    dropToast();
    setFocus(true);
  },
  end: () => {
    document.body.classList.remove("filming");
    setFocus(false);
    setTime(state.time);
  },
});
window.addEventListener("pagehide", () => view.save()); // what was changed in the last moment

placeCloud();
state.token = readToken();
if (state.token) poll();
else {
  online("offline", "no access");
  notice("Open this page from the tray icon: Open Brain.");
}
