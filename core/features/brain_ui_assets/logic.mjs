// The parts of the page that need neither a browser nor three.js. Tests: node --test test_logic.mjs

export const OWNER_COLOR = "#7FD4FF";
const DAY_MS = 86400000;

export const clamp = (value, low, high) => Math.min(high, Math.max(low, value));

export function hexToRgb(hex) { // 0..1 each; anything else is white
  const found = /^#([0-9a-f]{2})([0-9a-f]{2})([0-9a-f]{2})$/i.exec(hex || "");
  return found ? found.slice(1).map((part) => parseInt(part, 16) / 255) : [1, 1, 1];
}

export function seededRandom(seed) { // mulberry32: the same cloud on every visit
  let state = seed >>> 0;
  return () => {
    state = (state + 0x6d2b79f5) >>> 0;
    let mixed = Math.imul(state ^ (state >>> 15), 1 | state);
    mixed = (mixed + Math.imul(mixed ^ (mixed >>> 7), 61 | mixed)) ^ mixed;
    return ((mixed ^ (mixed >>> 14)) >>> 0) / 4294967296;
  };
}

export function pointInBall(random) { // in the unit ball: {at, r}
  const height = 2 * random() - 1;
  const angle = 2 * Math.PI * random();
  const r = random() ** (1 / 3);
  const flat = Math.sqrt(1 - height * height) * r;
  return { at: [flat * Math.cos(angle), flat * Math.sin(angle), height * r], r };
}

export const ambientAlpha = (r) => 0.16 * (1 - 0.85 * r); // 0.16 in the middle, nearly nothing at the rim

// ------------------------------------------------------------------ words

export const plural = (count, one, many) => `${count} ${count === 1 ? one : many}`;

export function cut(text, limit) {
  const flat = String(text).split(/\s+/).join(" ").trim();
  return flat.length <= limit ? flat : `${flat.slice(0, limit - 1).trimEnd()}…`;
}

export function displayName(speakerId, name) { // a guest whose name is not known has their Discord id as name
  if (name && name !== speakerId) return name;
  if (speakerId === "owner") return "owner";
  return speakerId.length <= 6 ? `guest ${speakerId}` : `guest …${speakerId.slice(-4)}`;
}

export function formatWhen(iso, now = new Date()) { // "14:03" today, "22 Dec, 14:03" this year, else "22 Dec 2025"
  const at = iso ? new Date(iso) : null;
  if (!at || Number.isNaN(at.getTime())) return "";
  const time = `${String(at.getHours()).padStart(2, "0")}:${String(at.getMinutes()).padStart(2, "0")}`;
  if (at.toDateString() === now.toDateString()) return time;
  const day = `${at.getDate()} ${at.toLocaleString("en", { month: "short" })}`;
  return at.getFullYear() === now.getFullYear() ? `${day}, ${time}` : `${day} ${at.getFullYear()}`;
}

export function lastLearned(data) { // the newest fact, or the last nightly pass if that was later
  const times = data.nodes.map((node) => node.created).concat(data.stats.consolidation_last)
    .filter((iso) => !Number.isNaN(Date.parse(iso || "")));
  return times.reduce((last, iso) => (last && Date.parse(last) >= Date.parse(iso) ? last : iso), null);
}

export function statLine(data, now = new Date()) {
  const { facts_total: facts, people, topics, relations } = data.stats;
  const parts = [plural(facts, "memory", "memories")];
  if (people > 1) parts.push(`${people} people`);
  parts.push(plural(topics, "topic", "topics"));
  if (relations > 0) parts.push(plural(relations, "relation", "relations"));
  parts.push(`last learned ${formatWhen(lastLearned(data), now) || "never"}`);
  return parts.join(" · ");
}

// ------------------------------------------------------------------ memories

export function matches(node, query, name = "") { // every word has to be in the text, a topic or the speaker's name
  const words = query.toLowerCase().split(/\s+/).filter(Boolean);
  const text = [node.content, ...(node.topics || []), name].join("\n").toLowerCase();
  return words.every((word) => text.includes(word));
}

// The one that Enter opens: the words as they were typed count most, then the importance, then the last use.
export function bestMatch(nodes, query, nameOf = () => "") {
  const phrase = query.trim().toLowerCase();
  if (!phrase) return null;
  const rank = (node) => {
    const content = node.content.toLowerCase();
    const exact = content.startsWith(phrase) ? 2 : content.includes(phrase) ? 1 : 0;
    return [exact, node.importance, Date.parse(node.last_retrieved || node.created || "") || 0];
  };
  let best = null;
  for (const node of nodes) {
    if (!matches(node, phrase, nameOf(node))) continue;
    const found = { id: node.id, rank: rank(node) };
    const differs = best ? found.rank.findIndex((value, i) => value !== best.rank[i]) : 0;
    if (!best || (differs >= 0 && found.rank[differs] > best.rank[differs])) best = found;
  }
  return best && best.id;
}

// What changed since the last answer. `known` is null before the first one: then nothing is new, it was just not loaded.
export function diffNodes(known, nodes) {
  const changes = { retrieved: [], added: [] };
  if (!known) return changes;
  for (const node of nodes) {
    const before = known.get(node.id);
    if (!before) changes.added.push(node.id);
    else if (node.retrieve_count > before.retrieve_count || (node.last_retrieved && node.last_retrieved !== before.last_retrieved)) {
      changes.retrieved.push(node.id);
    }
  }
  return changes;
}

export function lastConsolidation(events) { // in ms; 0 = never
  return events.filter((event) => event.type === "consolidation")
    .reduce((last, event) => Math.max(last, Date.parse(event.ts) || 0), 0);
}

export function usedRecently(node, now = Date.now()) {
  const age = now - Date.parse(node.last_retrieved || "");
  return age < DAY_MS; // false for NaN
}

export function litSize(node) { // 1.2 to 2.5 for an importance of 1 to 5, and larger once it was of use
  const base = 1.2 + (clamp(node.importance, 1, 5) - 1) * (1.3 / 4);
  return node.retrieve_count > 0 ? base * 1.6 : base;
}

export function related(nodeId, edges, nodes) { // [{node, how}], relations first, each node once
  const found = new Map();
  for (const type of ["relation", "neighbour"]) {
    for (const edge of edges) {
      if (edge.type !== type || (edge.from !== nodeId && edge.to !== nodeId)) continue;
      const other = edge.from === nodeId ? edge.to : edge.from;
      if (nodes.has(other) && !found.has(other)) {
        found.set(other, { node: nodes.get(other), how: type === "relation" ? edge.label || "related" : "nearby" });
      }
    }
  }
  return [...found.values()];
}

// ------------------------------------------------------------------ the timeline

export function createdMs(node) { // null = not known
  const at = Date.parse(node.created || "");
  return Number.isNaN(at) ? null : at;
}

export function timeRange(nodes) { // {from, to} of the memories that have a date, or null
  let range = null;
  for (const node of nodes) {
    const at = createdMs(node);
    if (at === null) continue;
    if (!range) range = { from: at, to: at };
    range.from = Math.min(range.from, at);
    range.to = Math.max(range.to, at);
  }
  return range;
}

// 0 is the oldest memory and 100 is everything, also what comes in later. Infinity = no limit.
export function cutoffAt(range, value) {
  if (!range || value >= 100) return Infinity;
  return range.from + ((range.to - range.from) * clamp(value, 0, 100)) / 100;
}

export function isBefore(node, cutoff) { // a memory without a date is never hidden: nobody knows when it came
  const at = createdMs(node);
  return at === null || at <= cutoff;
}

// ------------------------------------------------------------------ what stands out

export const SHADE = { later: 0.06, others: 0.08, unmatched: 0.15 };

export function shadeOf({ later, others, unmatched }, shade = 1) { // the strongest reason to be dim wins
  let least = shade;
  if (unmatched) least = Math.min(least, SHADE.unmatched);
  if (others) least = Math.min(least, SHADE.others);
  if (later) least = Math.min(least, SHADE.later);
  return least;
}

export function lobeView(points) { // where to look, and from how far, to see all these places. In the cloud's own units
  const middle = [0, 1, 2].map((axis) => {
    const values = points.map((point) => point[axis]);
    return (Math.min(...values) + Math.max(...values)) / 2;
  });
  const radius = Math.max(...points.map((point) => Math.hypot(...point.map((value, axis) => value - middle[axis]))));
  return { x: middle[0], y: middle[1], z: middle[2], distance: clamp(0.75 + 1.3 * radius, 0.85, 1.7) };
}

// What the next Esc undoes: one layer, the topmost first. A close-up from the search is one with its drawer.
export function topLayer({ confirming, zoomed, drawer, focus, person, query, timeline }) {
  if (confirming) return "confirming";
  if (zoomed) return "zoomed";
  if (drawer) return "drawer";
  if (focus) return "focus";
  if (person) return "person";
  if (query) return "query";
  return timeline ? "timeline" : null;
}
