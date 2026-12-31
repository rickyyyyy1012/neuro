// Small helpers for the page, shared by app.js, studio.js and recap.js. Texts are only ever set as text.

export const $ = (id) => document.getElementById(id);

export function element(tag, text, className) {
  const made = document.createElement(tag);
  if (text !== undefined) made.textContent = text;
  if (className) made.className = className;
  return made;
}

export function setText(id, text) {
  if ($(id).textContent !== text) $(id).textContent = text;
}

// Fill a list again only if something in it changed, and leave the keyboard focus where it was.
const drawn = new Map();
export function draw(id, signature, items) {
  const key = JSON.stringify(signature);
  if (drawn.get(id) === key) return;
  drawn.set(id, key);
  const focused = $(id).contains(document.activeElement) ? keyOf(document.activeElement) : undefined;
  $(id).replaceChildren(...items());
  if (focused) [...$(id).querySelectorAll("button")].find((button) => keyOf(button) === focused)?.focus({ preventScroll: true });
}

const keyOf = (part) => part?.dataset.node ?? part?.dataset.group ?? part?.dataset.key;
export const nothing = (tag, text) => [element(tag, text, "quiet")];
