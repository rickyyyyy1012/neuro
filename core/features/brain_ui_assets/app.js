// The brain dashboard. Fact texts come from Discord guests and a model: they are only ever set as text.
"use strict";

const POLL_MS = 15000;
const TIMEOUT_MS = 10000;
const TOKEN_KEY = "neuro-brain-token";
const DAY_MS = 86400000;
const MAX_LINKS = 60; // in the details of one node
const COLORS = {
  background: "#10141B", primary: "#7AA2F7", accent: "#E0B872", text: "#C8D0DC", secondary: "#8A94A8",
  success: "#9ECE8A", border: "#2A3245", relation: "#6B7489",
};
const $ = (id) => document.getElementById(id);
const reducedMotion = window.matchMedia("(prefers-reduced-motion: reduce)");

const state = {
  token: "", timer: 0, busy: false, expired: false, lastPoll: 0,
  nodes: new Map(), edges: [], recent: "", mood: [], selected: null, details: "",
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

function formatTime(raw) {
  const at = raw ? new Date(raw) : null;
  if (!at || Number.isNaN(at.getTime())) return "";
  return at.toLocaleString(undefined, { day: "numeric", month: "short", year: "numeric", hour: "2-digit", minute: "2-digit" });
}

function mix(color, other, share) { // share of `color`, 0..1
  const part = (hex, i) => parseInt(hex.slice(1 + 2 * i, 3 + 2 * i), 16);
  const channel = (i) => Math.round(part(color, i) * share + part(other, i) * (1 - share));
  return `rgb(${channel(0)}, ${channel(1)}, ${channel(2)})`;
}

function banner(text) {
  if ($("banner").textContent !== text) $("banner").textContent = text;
  $("banner").hidden = !text;
}

// ------------------------------------------------------------------ graph

const visNodes = new vis.DataSet();
const visEdges = new vis.DataSet();
const network = new vis.Network($("graph"), { nodes: visNodes, edges: visEdges }, {
  autoResize: true,
  layout: { improvedLayout: false, randomSeed: 7 }, // the same picture after a reload
  nodes: { borderWidth: 1, borderWidthSelected: 3, font: { color: COLORS.text, face: "Segoe UI, system-ui, sans-serif" } },
  edges: {
    width: 1, selectionWidth: 1, smooth: false, color: { color: COLORS.border, highlight: COLORS.primary, hover: COLORS.primary },
    font: { color: COLORS.secondary, size: 11, strokeWidth: 3, strokeColor: COLORS.background, face: "Segoe UI, system-ui, sans-serif" },
  },
  interaction: { hover: true, keyboard: { enabled: true, bindToWindow: false, autoFocus: false } },
  physics: {
    solver: "forceAtlas2Based",
    forceAtlas2Based: { gravitationalConstant: -70, centralGravity: 0.012, springLength: 110, springConstant: 0.06, damping: 0.6, avoidOverlap: 0.3 },
    stabilization: { iterations: 300, fit: true },
  },
});
network.on("click", (event) => select(event.nodes.length ? event.nodes[0] : null));
// With reduced motion the layout is worked out unseen, and then nothing moves.
network.on("stabilizationIterationsDone", () => {
  if (reducedMotion.matches) network.setOptions({ physics: { enabled: false } });
});

function recallShare(node) { // how bright: 1 = recalled this week
  const at = node.last_retrieved ? Date.parse(node.last_retrieved) : NaN;
  if (Number.isNaN(at)) return 0.45;
  const days = (Date.now() - at) / DAY_MS;
  if (days <= 7) return 1;
  return days <= 30 ? 0.72 : 0.45;
}

function sizeOf(nodes) { // facts by importance; while all have the same one, by how often they were recalled
  const facts = nodes.filter((node) => node.type === "fact");
  const varied = new Set(facts.map((node) => node.importance)).size > 1;
  $("legend-size").textContent = varied || !facts.length ? "Bigger: more important" : "Bigger: recalled more often";
  const value = (node) => (varied ? node.importance : Math.sqrt(node.retrieve_count));
  let low = Infinity;
  let high = -Infinity;
  for (const node of facts) {
    low = Math.min(low, value(node));
    high = Math.max(high, value(node));
  }
  return (node) => 6 + 10 * (high > low ? (value(node) - low) / (high - low) : 0.2);
}

function paint(node, factSize) {
  const own = node.speaker_id === "owner" ? COLORS.primary : COLORS.success;
  if (node.type === "person") return dress(node, own, "dot", 26, 18, own);
  if (node.type === "topic") return dress(node, COLORS.accent, "diamond", 13, 14, COLORS.accent);
  return dress(node, mix(own, COLORS.background, recallShare(node)), "dot", factSize(node), 11, own);
}

function dress(node, color, shape, size, fontSize, border) {
  const label = node.label.length > 34 ? `${node.label.slice(0, 33)}…` : node.label;
  return {
    id: node.id, label, shape, size, font: { size: fontSize },
    color: { background: color, border, highlight: { background: color, border: "#FFFFFF" }, hover: { background: color, border: COLORS.text } },
  };
}

function edgeStyle(edge) {
  const made = { id: JSON.stringify([edge.type, edge.from, edge.to, edge.label || ""]), from: edge.from, to: edge.to };
  if (edge.type === "relation") {
    Object.assign(made, { label: edge.label, dashes: true, arrows: { to: { enabled: true, scaleFactor: 0.5 } }, color: { color: COLORS.relation, highlight: COLORS.primary } });
  } else if (edge.type === "topic") {
    made.color = { color: mix(COLORS.accent, COLORS.background, 0.35), highlight: COLORS.accent };
  }
  return made;
}

// Give a DataSet only what differs from its last content. True if something appeared or went away.
function applyDifference(dataset, drawn, items, place) {
  const wanted = new Map(items.map((item) => [item.id, item]));
  const gone = [...drawn.keys()].filter((id) => !wanted.has(id));
  const added = [];
  const changed = [];
  for (const [id, item] of wanted) {
    const text = JSON.stringify(item);
    if (!drawn.has(id)) added.push(place ? { ...item, ...place(item) } : item);
    else if (drawn.get(id) !== text) changed.push(item);
    drawn.set(id, text);
  }
  gone.forEach((id) => drawn.delete(id));
  if (gone.length) dataset.remove(gone);
  if (added.length) dataset.add(added);
  if (changed.length) dataset.update(changed);
  return gone.length > 0 || added.length > 0;
}

const drawnNodes = new Map();
const drawnEdges = new Map();

function drawGraph(data) {
  const first = drawnNodes.size === 0;
  const neighbours = new Map();
  for (const edge of data.edges) {
    neighbours.set(edge.from, [...(neighbours.get(edge.from) || []), edge.to]);
    neighbours.set(edge.to, [...(neighbours.get(edge.to) || []), edge.from]);
  }
  const place = (item) => { // a new node starts next to one that it belongs to, not in the middle of the others
    const near = (neighbours.get(item.id) || []).find((id) => visNodes.get(id));
    if (!near) return {};
    const { [near]: at } = network.getPositions([near]);
    const angle = Math.random() * 2 * Math.PI;
    return at ? { x: at.x + 90 * Math.cos(angle), y: at.y + 90 * Math.sin(angle) } : {};
  };
  const factSize = sizeOf(data.nodes);
  const nodes = data.nodes.map((node) => paint(node, factSize));
  const edges = [...new Map(data.edges.map((edge) => [edgeStyle(edge).id, edgeStyle(edge)])).values()];
  if (first) { // both at once, so that the first layout knows the edges
    applyDifference(visNodes, drawnNodes, nodes);
    applyDifference(visEdges, drawnEdges, edges);
    network.setData({ nodes: visNodes, edges: visEdges });
    return;
  }
  const moved = [applyDifference(visNodes, drawnNodes, nodes, place), applyDifference(visEdges, drawnEdges, edges)];
  if (reducedMotion.matches && moved.includes(true)) {
    network.setOptions({ physics: { enabled: true } });
    network.stabilize(150);
  }
}

// ------------------------------------------------------------------ details

function select(id, { reveal = false } = {}) {
  const from = document.activeElement;
  state.selected = id && state.nodes.has(id) ? id : null;
  if (state.selected) {
    network.selectNodes([id]);
    if (reveal) {
      $("stage").scrollIntoView({ block: "nearest" }); // in a narrow window the lists are far below the graph
      network.focus(id, {
        scale: Math.max(network.getScale(), 0.9), locked: false,
        animation: reducedMotion.matches ? false : { duration: 400, easingFunction: "easeInOutQuad" },
      });
    }
  } else {
    network.unselectAll();
  }
  showDetails();
  markCurrent();
  // The button that was pressed may be gone with the old details: keep the keyboard where the new ones are.
  if (state.selected && from && from !== document.body && !from.isConnected) $("details").focus();
}

function markCurrent() {
  for (const button of $("recent").querySelectorAll("button")) {
    button.setAttribute("aria-current", String(button.dataset.node === state.selected));
  }
}

function nodeButton(id, text, note) {
  const button = element("button", text);
  button.type = "button";
  button.dataset.node = id;
  if (note) button.append(element("small", note));
  button.addEventListener("click", () => select(id, { reveal: true }));
  const item = element("li");
  item.append(button);
  return item;
}

function linksOf(id) {
  const groups = { People: [], Topics: [], Related: [], Facts: [] };
  for (const edge of state.edges) {
    if (edge.from !== id && edge.to !== id) continue;
    const other = state.nodes.get(edge.from === id ? edge.to : edge.from);
    if (!other) continue;
    if (edge.type === "relation") groups.Related.push([other, edge.from === id ? edge.label : `${edge.label} (from there)`]);
    else if (other.type === "person") groups.People.push([other]);
    else if (other.type === "topic") groups.Topics.push([other]);
    else groups.Facts.push([other]);
  }
  return groups;
}

function showDetails() {
  const node = state.nodes.get(state.selected);
  const groups = node ? linksOf(node.id) : {};
  const text = node ? JSON.stringify([node, groups]) : "";
  if (text === state.details) return; // nothing new: a poll must not take the focus or the scroll position
  state.details = text;
  $("details").hidden = !node;
  if (!node) return;

  $("details-title").textContent = node.type === "fact" ? "Fact" : node.label;
  $("details-content").textContent = node.type === "fact" ? node.content : "";
  const fields = [];
  if (node.type === "fact") {
    fields.push(["Importance", node.importance.toLocaleString(undefined, { maximumFractionDigits: 2 })]);
    fields.push(["Learned", formatTime(node.created) || "unknown"]);
    fields.push(["Last recalled", formatTime(node.last_retrieved) || "never"]);
    fields.push(["Times recalled", node.retrieve_count.toLocaleString()]);
  } else {
    fields.push(["Kind", node.type === "topic" ? "Topic" : node.speaker_id === "owner" ? "Owner" : "Guest"]);
    fields.push(["Facts", groups.Facts.length.toLocaleString()]);
  }
  $("details-fields").replaceChildren(...fields.flatMap(([name, value]) => [element("dt", name), element("dd", value)]));

  const sections = [];
  for (const [name, links] of Object.entries(groups)) {
    if (!links.length) continue;
    const list = element("ul", undefined, "links");
    const shown = links.slice(0, MAX_LINKS);
    list.append(...shown.map(([other, note]) => nodeButton(other.id, other.content || other.label, note)));
    sections.push(element("h3", name), list);
    if (links.length > shown.length) sections.push(element("p", `and ${links.length - shown.length} more`, "quiet"));
  }
  $("details-links").replaceChildren(...sections);
  $("details").parentElement.scrollTop = 0;
}

// ------------------------------------------------------------------ stats and recent facts

function showStats(stats) {
  const count = (value) => (typeof value === "number" ? value.toLocaleString() : "–");
  const set = (id, text) => { $(id).textContent = text; };
  set("stat-facts", count(stats.facts_total));
  set("stat-facts-sub", `${count(stats.facts_owner)} owner, ${count(stats.facts_guest)} guests`);
  set("stat-retrieved", count(stats.facts_retrieved_30d));
  set("stat-importance", count(stats.avg_importance));
  set("stat-turns", count(stats.turns_total));
  set("stat-turns-sub", `${count(stats.turns_today)} today`);
  set("stat-requests", count(stats.requests_today));
  set("stat-requests-sub", `of ${count(stats.requests_limit)}`);
  set("stat-chats", count(stats.chats));
  set("stat-diary", count(stats.diary_entries));
  set("stat-consolidation", formatTime(stats.consolidation_last) || "never");
}

function showRecent(facts) {
  const text = JSON.stringify(facts);
  if (text === state.recent) return;
  state.recent = text;
  const who = (fact) => (state.nodes.get(`person:${fact.speaker_id}`) || {}).label || "";
  const note = (fact) => [who(fact), formatTime(fact.created)].filter(Boolean).join(", ");
  const focused = $("recent").contains(document.activeElement) ? document.activeElement.dataset.node : null;
  $("recent").replaceChildren(...facts.map((fact) => nodeButton(fact.id, fact.content, note(fact))));
  $("recent-empty").hidden = facts.length > 0;
  if (focused) [...$("recent").querySelectorAll("button")].find((button) => button.dataset.node === focused)?.focus();
}

// ------------------------------------------------------------------ mood chart

const PLOT = { left: 26, right: 292, top: 8, bottom: 108 };

function shape(tag, attributes, text) { // in the namespace of the <svg> that is in the page
  const made = document.createElementNS($("mood").namespaceURI, tag);
  for (const [name, value] of Object.entries(attributes)) made.setAttribute(name, value);
  if (text !== undefined) made.textContent = text;
  return made;
}

const moodY = (value) => PLOT.bottom - Math.min(1, Math.max(0, value)) * (PLOT.bottom - PLOT.top);

function moodX(at) {
  const first = state.mood[0].at;
  const span = state.mood[state.mood.length - 1].at - first;
  return span ? PLOT.left + ((at - first) / span) * (PLOT.right - PLOT.left) : (PLOT.left + PLOT.right) / 2;
}

function showMood(history) {
  const text = JSON.stringify(history);
  if (text === $("mood").dataset.drawn) return;
  $("mood").dataset.drawn = text;
  state.mood = history.map((point) => ({ ...point, at: Date.parse(point.ts) })).filter((point) => !Number.isNaN(point.at));
  state.mood.sort((a, b) => a.at - b.at);
  const points = state.mood;
  $("mood").toggleAttribute("hidden", !points.length);
  $("mood-legend").hidden = !points.length;
  $("mood-empty").hidden = points.length > 0;
  if (!points.length) return;

  const parts = [];
  for (const value of [0, 0.5, 1]) {
    parts.push(shape("line", { class: "grid", x1: PLOT.left, x2: PLOT.right, y1: moodY(value), y2: moodY(value) }));
    parts.push(shape("text", { x: PLOT.left - 6, y: moodY(value) + 4, "text-anchor": "end" }, String(value)));
  }
  const first = points[0].at;
  const last = points[points.length - 1].at;
  const tick = last - first < 1.5 * DAY_MS ? { hour: "2-digit", minute: "2-digit" } : { day: "numeric", month: "short" };
  const ticks = last > first ? [[first, "start"], [(first + last) / 2, "middle"], [last, "end"]] : [[first, "middle"]];
  for (const [at, anchor] of ticks) {
    parts.push(shape("text", { x: moodX(at), y: 125, "text-anchor": anchor }, new Date(at).toLocaleString(undefined, tick)));
  }
  for (const name of ["energy", "mischief"]) {
    const line = points.map((point, i) => `${i ? "L" : "M"}${moodX(point.at).toFixed(1)} ${moodY(point[name]).toFixed(1)}`);
    parts.push(shape("path", { class: name, d: line.join("") }));
  }
  parts.push(shape("line", { class: "cursor", id: "mood-cursor", y1: PLOT.top, y2: PLOT.bottom }));
  for (const name of ["energy", "mischief"]) parts.push(shape("circle", { class: name, id: `mood-dot-${name}`, r: 5 }));
  $("mood").replaceChildren(...parts);
  readMood(null);
}

function readMood(at) { // the values of the point nearest to `at`, or the newest ones
  const points = state.mood;
  if (!points.length) return;
  let point = points[points.length - 1];
  if (at !== null) for (const other of points) if (Math.abs(other.at - at) < Math.abs(point.at - at)) point = other;
  $("mood-when").textContent = at === null ? "now" : formatTime(point.ts);
  $("mood-cursor").toggleAttribute("hidden", at === null);
  $("mood-cursor").setAttribute("x1", moodX(point.at));
  $("mood-cursor").setAttribute("x2", moodX(point.at));
  for (const name of ["energy", "mischief"]) {
    $(`mood-${name}`).textContent = point[name].toFixed(2);
    $(`mood-dot-${name}`).setAttribute("cx", moodX(point.at));
    $(`mood-dot-${name}`).setAttribute("cy", moodY(point[name]));
  }
}

$("mood").addEventListener("pointermove", (event) => {
  if (state.mood.length < 2) return;
  const box = $("mood").getBoundingClientRect();
  const x = ((event.clientX - box.left) / box.width) * 300;
  const share = (x - PLOT.left) / (PLOT.right - PLOT.left);
  const first = state.mood[0].at;
  readMood(first + share * (state.mood[state.mood.length - 1].at - first));
});
$("mood").addEventListener("pointerleave", () => readMood(null));

// ------------------------------------------------------------------ polling

function show(data) {
  state.nodes = new Map(data.nodes.map((node) => [node.id, node]));
  state.edges = data.edges;
  drawGraph(data);
  $("empty").hidden = data.stats.facts_total > 0;
  $("legend-owner").textContent = (state.nodes.get("person:owner") || { label: "Owner" }).label;
  showStats(data.stats);
  showRecent(data.recent_facts);
  showMood(data.mood_history);
  if (state.selected) select(state.selected); // still selected after the update, or gone with its node
}

function expire(text) {
  state.expired = true; // this page's token will never be valid again, so asking on would be no use
  banner(text);
}

async function poll() {
  window.clearTimeout(state.timer);
  if (state.busy || state.expired || document.hidden) return;
  state.busy = true;
  state.lastPoll = Date.now();
  try {
    const response = await fetch("/brain/data", {
      headers: { Authorization: `Bearer ${state.token}` }, cache: "no-store", signal: AbortSignal.timeout(TIMEOUT_MS),
    });
    if (response.status === 401) {
      expire("This page is out of date: Neuro's service was restarted. Open the page from the tray icon again.");
      return;
    }
    if (!response.ok) throw new Error(`status ${response.status}`);
    const data = await response.json();
    if (data.error) {
      banner("Neuro's memory can't be read right now. Trying again in a few seconds.");
    } else {
      banner("");
      show(data);
    }
  } catch (error) {
    if (error instanceof TypeError || error.name === "TimeoutError" || error.message.startsWith("status")) {
      banner("Neuro's service does not answer. This is what it said last; trying again every 15 seconds.");
    } else {
      banner("Something went wrong on this page. Reload it.");
    }
    console.warn("brain dashboard:", error.message);
  } finally {
    state.busy = false;
    if (!state.expired) state.timer = window.setTimeout(poll, POLL_MS);
  }
}

document.addEventListener("visibilitychange", () => {
  window.clearTimeout(state.timer);
  if (!document.hidden) state.timer = window.setTimeout(poll, Math.max(0, state.lastPoll + POLL_MS - Date.now()));
});
document.addEventListener("keydown", (event) => {
  if (event.key === "Escape" && state.selected) select(null);
});
$("close").addEventListener("click", () => { select(null); $("fit").focus(); });
$("fit").addEventListener("click", () => network.fit({ animation: !reducedMotion.matches }));

state.token = readToken();
if (state.token) poll();
else expire("Open this page from Neuro's tray icon: it needs the key that the tray passes on.");
