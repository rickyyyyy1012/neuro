// In-orb settings panel (Settings button on the hover bar). Keyboard-first, like the
// terminal's F1 modal: Up/Down (or Tab/Shift+Tab) move, Enter/Space activates,
// Left/Right change the theme, Esc closes. Values persist to config.toml [orb] through
// the orb server (ws_client.js registers a store); with --fake they only last the session.
(function (root, factory) {
  const api = factory();
  if (typeof module === "object" && module.exports) module.exports = api;
  else root.OrbSettingsPanel = api;
})(typeof self !== "undefined" ? self : this, function () {
  "use strict";

  const THEMES = ["midnight", "mono", "amber"];
  const ROWS = ["theme", "mute", "size"];
  const TERMINAL_HINT = "Model, memory and the rest: press F1 in the neuro-chat terminal.";

  function cycleTheme(theme, dir) {
    const i = THEMES.indexOf(theme);
    const n = THEMES.length;
    return THEMES[(((i < 0 ? 0 : i) + (dir < 0 ? -1 : 1)) % n + n) % n];
  }

  function createModel(values) {
    const v = values || {};
    return {
      index: 0,
      theme: THEMES.includes(v.theme) ? v.theme : THEMES[0],
      muted: Boolean(v.muted),
    };
  }

  /**
   * Pure key handling. Returns {model, action} where action is one of
   *   null | {type: "close"} | {type: "theme", theme} | {type: "mute", muted} | {type: "reset-size"}
   * `key` is a KeyboardEvent.key; `shift` is whether Shift is held.
   */
  function handleKey(model, key, shift) {
    const m = Object.assign({}, model);
    const n = ROWS.length;
    const row = ROWS[m.index];
    switch (key) {
      case "ArrowDown":
        m.index = (m.index + 1) % n;
        return { model: m, action: null };
      case "ArrowUp":
        m.index = (m.index - 1 + n) % n;
        return { model: m, action: null };
      case "Tab":
        m.index = (m.index + (shift ? -1 : 1) + n) % n;
        return { model: m, action: null };
      case "Escape":
        return { model: m, action: { type: "close" } };
      case "ArrowLeft":
      case "ArrowRight":
        if (row !== "theme") return { model: m, action: null };
        m.theme = cycleTheme(m.theme, key === "ArrowLeft" ? -1 : 1);
        return { model: m, action: { type: "theme", theme: m.theme } };
      case "Enter":
      case " ":
        if (row === "theme") {
          m.theme = cycleTheme(m.theme, 1);
          return { model: m, action: { type: "theme", theme: m.theme } };
        }
        if (row === "mute") {
          m.muted = !m.muted;
          return { model: m, action: { type: "mute", muted: m.muted } };
        }
        return { model: m, action: { type: "reset-size" } };
      default:
        return { model: m, action: null };
    }
  }

  function rowLabel(model, row) {
    if (row === "theme") return ["Theme", model.theme];
    if (row === "mute") return ["Voice", model.muted ? "muted" : "on"];
    return ["Orb size", "reset"];
  }

  // ------------------------------------------------------------- browser

  let el = null;
  let model = createModel();
  let store = null; // {save({theme?, muted?})}
  let opener = null;

  function render() {
    if (!el) return;
    const list = el.querySelector("#settings-rows");
    list.textContent = "";
    ROWS.forEach((row, i) => {
      const [label, value] = rowLabel(model, row);
      const li = document.createElement("li");
      li.id = `settings-row-${row}`;
      li.setAttribute("role", "option");
      li.setAttribute("aria-selected", String(i === model.index));
      li.className = i === model.index ? "sel" : "";
      const l = document.createElement("span");
      l.textContent = label;
      const v = document.createElement("span");
      v.className = "val";
      v.textContent = row === "theme" ? `\u2039 ${value} \u203A` : value;
      li.append(l, v);
      li.addEventListener("click", () => {
        model.index = i;
        apply(handleKey(model, "Enter", false));
      });
      list.appendChild(li);
    });
    list.setAttribute("aria-activedescendant", `settings-row-${ROWS[model.index]}`);
  }

  function apply(res) {
    model = res.model;
    const a = res.action;
    const UI = window.OrbUI;
    if (a && a.type === "close") return close();
    if (a && a.type === "theme") {
      UI.setTheme(a.theme);
      if (store) store.save({ theme: a.theme });
    } else if (a && a.type === "mute") {
      UI.setMuted(a.muted); // fires orb:mute; ws_client persists it
    } else if (a && a.type === "reset-size") {
      if (window.orbBridge && window.orbBridge.resetSize) window.orbBridge.resetSize();
      UI.showChip("Size reset", 900);
    }
    render();
  }

  function isOpen() {
    return Boolean(el && el.classList.contains("open"));
  }

  function open() {
    if (!el) return;
    const UI = window.OrbUI;
    model = createModel({ theme: UI.theme, muted: UI.muted });
    opener = document.activeElement;
    el.classList.add("open");
    el.setAttribute("aria-hidden", "false");
    render();
    el.querySelector("#settings-rows").focus();
  }

  function close() {
    if (!el) return;
    el.classList.remove("open");
    el.setAttribute("aria-hidden", "true");
    const back = opener && opener !== document.body && opener.focus ? opener : document.getElementById("btn-settings");
    if (back && back.focus) back.focus();
    opener = null;
  }

  function toggle() {
    if (isOpen()) close();
    else open();
  }

  /** Keep the panel in step with values that arrive from the server. */
  function sync(values) {
    model = Object.assign(model, createModel(Object.assign({ theme: model.theme, muted: model.muted }, values)), {
      index: model.index,
    });
    render();
  }

  function setStore(s) {
    store = s;
  }

  function boot() {
    el = document.getElementById("settings");
    if (!el) return;
    el.querySelector("#settings-hint").textContent = TERMINAL_HINT;
    el.addEventListener("keydown", (e) => {
      if (e.ctrlKey || e.altKey || e.metaKey) return; // Ctrl+Q still quits
      const res = handleKey(model, e.key, e.shiftKey);
      const handled = res.action || res.model.index !== model.index;
      if (handled || e.key === "Tab") e.preventDefault();
      e.stopPropagation();
      apply(res);
    });
  }

  if (typeof window !== "undefined" && typeof document !== "undefined") {
    window.addEventListener("DOMContentLoaded", boot);
  }

  return {
    THEMES, ROWS, TERMINAL_HINT, cycleTheme, createModel, handleKey,
    open, close, toggle, isOpen, sync, setStore,
  };
});
