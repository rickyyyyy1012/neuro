// The parts of the page that need neither a browser nor three.js. Tests: node --test test_logic.mjs

const DAY_MS = 86400000;

export const clamp = (value, low, high) => Math.min(high, Math.max(low, value));

export function hexToRgb(hex) { // 0..1 each; anything else is white
  const found = /^#([0-9a-f]{2})([0-9a-f]{2})([0-9a-f]{2})$/i.exec(hex || "");
  return found ? found.slice(1).map((part) => parseInt(part, 16) / 255) : [1, 1, 1];
}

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

export function formatAgo(iso, now = new Date()) { // "just now", "5 min ago", and after an hour as formatWhen
  const minutes = Math.floor((now - Date.parse(iso || "")) / 60000);
  if (!(minutes < 60)) return formatWhen(iso, now);
  return minutes < 1 ? "just now" : `${minutes} min ago`;
}

const latest = (times) => times.filter((iso) => !Number.isNaN(Date.parse(iso || "")))
  .reduce((last, iso) => (last && Date.parse(last) >= Date.parse(iso) ? last : iso), null);

export function lastLearned(data) { // the newest fact, or the last nightly pass if that was later
  return latest(data.nodes.map((node) => node.created).concat(data.stats.consolidation_last));
}

export const newestMemory = (nodes) => latest([...nodes].map((node) => node.created));

export function newSince(nodes, seen) { // the ids of what came after `seen`; before the first visit nothing is new
  const from = Date.parse(seen || "");
  return Number.isNaN(from) ? [] : [...nodes].filter((node) => createdMs(node) > from).map((node) => node.id);
}

// Above the map: when the newest memory came, and when a memory or a tidy-up last changed the map. "" without memories.
// `fresh`: how many memories came since the last visit.
export function updateLine(data, now = new Date(), fresh = 0) {
  const memory = formatAgo(newestMemory(data.nodes), now);
  const tidied = data.recent_events.filter((event) => event.type === "consolidation").map((event) => event.ts);
  const map = formatAgo(latest(data.nodes.map((node) => node.updated_at).concat(tidied, data.stats.consolidation_last)), now);
  return [memory && `Last memory ${memory}`, memory && map && `Map updated ${map}`, memory && fresh > 0 && `${fresh} new since your last visit`].filter(Boolean).join(" · ");
}

export function statLine({ facts_total: facts, people, relations }) {
  const parts = [String(facts)];
  if (relations > 0) parts.push(plural(relations, "link", "links"));
  if (people > 1) parts.push(`${people} people`);
  return parts.join(" · ");
}

// ------------------------------------------------------------------ memories

export function matches(node, query, name = "") { // every word has to be in the text, a topic, the group or the speaker's name
  const words = query.toLowerCase().split(/\s+/).filter(Boolean);
  const text = [node.content, ...(node.topics || []), node.group || "", name].join("\n").toLowerCase();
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

export function usedRecently(node, now = Date.now()) {
  const age = now - Date.parse(node.last_retrieved || "");
  return age < DAY_MS; // false for NaN
}

export const discSize = (node) => 9 + (clamp(node.importance, 1, 5) - 1) * 3.25; // the diameter: 9 to 22 pixels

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

// The replay goes from memory to memory, each for as long as the next: most come in bursts, with empty days in between.
export const memoryTimes = (nodes) => [...nodes].map(createdMs).filter((at) => at !== null).sort((a, b) => a - b);
export const replayMs = (count) => clamp(count * 350, 4000, 20000);

export function replayValue(times, share) { // 0..1 of the replay -> 0..100 on the timeline
  const last = times.length - 1;
  if (last < 1 || share >= 1 || times[last] === times[0]) return 100;
  const at = Math.max(0, share) * last;
  const from = times[Math.floor(at)];
  const now = from + (times[Math.floor(at) + 1] - from) * (at % 1);
  return (100 * (now - times[0])) / (times[last] - times[0]);
}

// ------------------------------------------------------------------ the mood

const MOOD_EDGE = 4; // room for the dot at the end of a line

// The [x, y] points of a line for each dial. The width is a day and ends at the newest point. null = too few for a line,
// or a service from before there was a history.
export function moodLines(history, { width, height }) {
  if (!history || history.length < 2) return null;
  const newest = Date.parse(history[history.length - 1].ts);
  const place = (share, length) => Math.round((MOOD_EDGE + clamp(share, 0, 1) * (length - 2 * MOOD_EDGE)) * 10) / 10;
  const line = (dial) => history.map((point) => [place(1 - (newest - Date.parse(point.ts)) / DAY_MS, width), place(1 - point[dial], height)]);
  return { energy: line("energy"), mischief: line("mischief") };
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
  return { x: middle[0], y: middle[1], z: middle[2], distance: clamp(0.7 + 1.5 * radius, 0.85, 1.7) };
}

// The memory that the message after an action offers to bring back, or null. An Undo that failed can be tried again,
// unless the service said why it will not work.
export function undoFor(action, id, done, reason) {
  if (action === "forget") return done ? id : null;
  return action === "restore" && !done && !reason ? id : null;
}

// What the next Esc undoes: one layer, the topmost first. A close-up from the search is one with its drawer.
export function topLayer({ confirming, zoomed, drawer, focus, group, query, timeline }) {
  if (confirming) return "confirming";
  if (zoomed) return "zoomed";
  if (drawer) return "drawer";
  if (focus) return "focus";
  if (group) return "group";
  if (query) return "query";
  return timeline ? "timeline" : null;
}
