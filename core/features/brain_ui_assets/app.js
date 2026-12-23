// The page around the cloud: polling, tabs, search, the drawer. Fact texts come from Discord guests and a model: they
// are only ever set as text.
import { Cloud } from "./cloud.js";
import {
  OWNER_COLOR, bestMatch, clamp, cut, diffNodes, displayName, formatWhen, lastConsolidation, matches, plural, related, statLine,
} from "./logic.mjs";

const POLL_MS = 5000;
const TIMEOUT_MS = 10000;
const TOKEN_KEY = "neuro-brain-token";
const NARROW_PX = 760;
const EVENT_NAMES = { new_fact: "learned", retrieval: "recalled", consolidation: "consolidated", diary: "diary" };
const $ = (id) => document.getElementById(id);

const state = {
  token: "", timer: 0, busy: false, expired: false,
  data: null, nodes: new Map(), people: new Map(), known: null, consolidated: 0,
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

const personOf = (speakerId) => state.people.get(speakerId) || { name: displayName(speakerId, ""), color: speakerId === "owner" ? OWNER_COLOR : "" };

function personTag(speakerId, name) {
  const person = personOf(speakerId);
  const tag = element("span", undefined, "person");
  const dot = element("span", undefined, "dot");
  if (person.color) dot.style.setProperty("--dot", person.color);
  tag.append(dot, element("span", name || person.name));
  return tag;
}

function importanceBar(importance) {
  const bar = element("span", undefined, "bar");
  bar.style.setProperty("--share", `${(clamp(importance, 0, 5) / 5) * 100}%`);
  bar.setAttribute("role", "img");
  bar.setAttribute("aria-label", `importance ${importance} of 5`);
  return bar;
}

// Fill a list again only if something in it changed, and leave the keyboard focus where it was.
function draw(id, signature, items) {
  const key = JSON.stringify(signature);
  if (state.drawn.get(id) === key) return;
  state.drawn.set(id, key);
  const focused = $(id).contains(document.activeElement) ? document.activeElement.dataset.node : undefined;
  $(id).replaceChildren(...items());
  if (focused) $(id).querySelector(`[data-node="${CSS.escape(focused)}"]`)?.focus({ preventScroll: true });
}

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
  setText("tooltip-text", node.label);
  $("tooltip").style.setProperty("--dot", personOf(node.speaker_id).color);
}

window.addEventListener("pointermove", (event) => {
  const tip = $("tooltip");
  const left = Math.min(event.clientX + 16, window.innerWidth - Math.max(tip.offsetWidth, 200) - 12);
  tip.style.transform = `translate(${left}px, ${Math.max(8, event.clientY - 28)}px)`;
});

function placeCloud() { // right of the middle, unless something is there
  if (!cloud) return;
  const open = $("drawer").classList.contains("open");
  let shift = 0.12;
  if (window.innerWidth < NARROW_PX) shift = 0;
  else if (state.tab !== "mind") shift = open ? 0.1 : 0.26;
  else if (document.body.classList.contains("focus")) shift = open ? -0.1 : 0;
  else if (open) shift = -0.04;
  cloud.setShift(shift);
}

window.addEventListener("resize", placeCloud);

// ------------------------------------------------------------------ data

function schedule() {
  clearTimeout(state.timer);
  if (!state.expired && !document.hidden) state.timer = setTimeout(poll, POLL_MS);
}

async function poll() {
  if (state.busy || state.expired) return;
  state.busy = true;
  try {
    const answer = await fetch("/brain/data", {
      headers: { Authorization: `Bearer ${state.token}` }, cache: "no-store", signal: AbortSignal.timeout(TIMEOUT_MS),
    });
    if (answer.status === 401) {
      state.expired = true; // the token is a new one after every start of the service
      online("offline", "link expired");
      if (!state.data) setText("stats", "");
      notice("This link is no longer valid, because Neuro was restarted. Open it again: tray icon, Open Brain.");
      return;
    }
    if (!answer.ok) throw new Error(`HTTP ${answer.status}`);
    const data = await answer.json();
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
    schedule();
  }
}

document.addEventListener("visibilitychange", () => (document.hidden ? clearTimeout(state.timer) : poll()));

function show(data) {
  state.data = data;
  state.nodes = new Map(data.nodes.map((node) => [node.id, node]));
  state.people = new Map(data.people.map((person) => [person.speaker_id, { ...person, name: displayName(person.speaker_id, person.name) }]));
  const changes = diffNodes(state.known, data.nodes);
  state.known = state.nodes;

  setText("stats", statLine(data));
  setText("requests", `${data.stats.requests_today} / ${data.stats.requests_limit} requests`);
  const energy = clamp(data.mood.energy, 0, 1);
  $("mood-fill").setAttribute("stroke-dasharray", `${energy * 100} 100`);
  const mood = `energy ${energy.toFixed(2)} · mischief ${data.mood.mischief.toFixed(2)}`;
  if ($("mood").title !== mood) $("mood").title = mood;
  $("tint").style.setProperty("--tint", (0.03 * energy).toFixed(4));

  const consolidated = lastConsolidation(data.recent_events);
  const isNews = state.consolidated !== null && consolidated > state.consolidated && state.drawn.size > 0;
  state.consolidated = consolidated;
  if (cloud) {
    cloud.setData(data.nodes, data.edges, new Map(data.people.map((person) => [person.speaker_id, person.color])), changes.added);
    cloud.pulse(changes.retrieved);
    if (isNews) cloud.sweep();
  }
  if (state.selected && !state.nodes.has(state.selected)) closeDrawer(); // merged into another one
  search(false);
  drawTexts();
  drawDrawer();
  $("empty").hidden = state.tab !== "mind" || data.nodes.length > 0;
}

// ------------------------------------------------------------------ search

function search(isTyped) {
  const query = state.query.trim();
  const found = query ? new Set([...state.nodes.values()].filter((node) => matches(node, query, personOf(node.speaker_id).name)).map((node) => node.id)) : null;
  setText("found", found ? (found.size ? plural(found.size, "match", "matches") : "no matches") : "");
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
  const id = bestMatch(state.nodes.values(), state.query, (node) => personOf(node.speaker_id).name);
  if (!id) return;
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
  const nodes = [...state.nodes.values()].filter((node) => !found || found.has(node.id)).sort((a, b) => age(b) - age(a));
  const signature = [new Date().toDateString(), nodes.map((node) => [node, personOf(node.speaker_id)])];
  draw("memory-list", signature, () => nodes.map((node) => {
    const facts = element("span", undefined, "facts");
    facts.append(
      personTag(node.speaker_id), importanceBar(node.importance), element("span", `recalled ${node.retrieve_count}×`),
      element("span", node.last_retrieved ? `last used ${formatWhen(node.last_retrieved)}` : "never used"),
    );
    return row(node, 80, facts);
  }));
  markRows();
  $("memory-none").hidden = nodes.length > 0;
  setText("memory-none", found ? "Nothing matches." : "No memories yet — chat with Neuro and facts will appear here.");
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
    const who = element("dt");
    who.append(personTag(entry.speaker_id, displayName(entry.speaker_id, entry.name)));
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
    item.append(element("time", entry.date), element("span", entry.preview, "wide"));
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
  const importance = element("dd");
  importance.append(importanceBar(node.importance), element("span", String(Math.round(node.importance * 10) / 10)));
  const speaker = element("dd");
  speaker.append(personTag(node.speaker_id));
  const fields = [
    ["Speaker", speaker], ["Importance", importance], ["Recalled", element("dd", plural(node.retrieve_count, "time", "times"))],
    ["Last used", element("dd", formatWhen(node.last_retrieved) || "never")], ["Created", element("dd", formatWhen(node.created) || "unknown")],
  ];
  if (node.category) fields.push(["Category", element("dd", node.category)]);
  $("detail-fields").replaceChildren(...fields.flatMap(([name, value]) => [element("dt", name), value]));
  $("detail-topics").hidden = !node.topics.length;
  $("detail-topics").replaceChildren(...node.topics.map((topic) => element("li", topic)));
  const others = related(node.id, state.data.edges, state.nodes);
  $("detail-related-title").hidden = !others.length;
  draw("detail-related", [node.id, others], () => others.map(({ node: other, how }) => row(other, 80, element("span", how, "facts"))));
}

$("close").addEventListener("click", closeDrawer);

function clickedNothing() { // an empty place in the cloud. On a touch screen this is the way out of focus mode
  if ($("drawer").classList.contains("open")) closeDrawer();
  else if (document.body.classList.contains("focus") && window.matchMedia("(hover: none)").matches) setFocus(false);
}

document.addEventListener("click", (event) => {
  const path = event.composedPath(); // as it was at the click: what was clicked may be gone from the page by now
  const opener = path.find((part) => part.dataset?.node);
  if (opener) openDrawer(opener.dataset.node, opener);
  else if (!path.includes($("drawer")) && !path.includes($("cloud"))) closeDrawer();
});

// ------------------------------------------------------------------ labels, focus, keys

$("toggle-labels").addEventListener("click", () => {
  const on = $("toggle-labels").getAttribute("aria-pressed") !== "true";
  $("toggle-labels").setAttribute("aria-pressed", String(on));
  if (cloud) cloud.setLabels(on);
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
  if (state.zoomed) { // back to how it was before Enter, in one go
    closeDrawer();
    clearSearch();
  } else if ($("drawer").classList.contains("open")) closeDrawer();
  else if (document.body.classList.contains("focus")) setFocus(false);
  else if (state.query) clearSearch();
});

// ------------------------------------------------------------------ the hint, once per visit

const hideTips = () => $("tips").classList.add("gone");
setTimeout(hideTips, 8000);
window.addEventListener("pointerdown", hideTips, { once: true });

// ------------------------------------------------------------------ start

placeCloud();
state.token = readToken();
if (state.token) poll();
else {
  online("offline", "no access");
  setText("stats", "");
  notice("Open this page from the tray icon: Open Brain.");
}
