// How the map is set up: its look, 2D or 3D, where memories were dragged to, and the saved looks. The service keeps all of it in one
// file, so that the desktop app and a browser show the same. `View` holds it and saves it; `drawStudio` is the panel "Customize".
import { $, draw, element } from "./dom.js";
import { DIALS, STARTERS, applyPreset, colorOf, dialOf, presetLook, sameLook, shownName, withGroup, withPart } from "./logic.mjs";

const SAVE_AFTER_MS = 400; // a slider changes many times a second

export class View {
  // `ask(method, path, body)` gives the service's answer or throws; `onChange(view)` shows it; `onProblem(text)` tells the user.
  constructor(ask, onChange, onProblem) {
    this.ask = ask;
    this.onChange = onChange;
    this.onProblem = onProblem;
    this.now = { flat: false, look: {}, places: { "3d": {}, "2d": {} }, presets: [] };
    this.revision = null; // of what we have; null: nothing was loaded yet
    this.unsaved = new Set(); // the names of the parts that the service does not have yet
    this.timer = 0;
  }

  async follow(revision) { // the service has this one now: load it, unless we have it, or something newer
    if (revision === this.revision || this.unsaved.size) return;
    const answer = await this.ask("GET", "/brain/view");
    if (this.unsaved.size) return; // changed while we waited
    this.revision = answer.revision;
    this.now = answer.view;
    this.onChange(this.now);
  }

  change(parts) { // shown at once, saved in a moment
    Object.assign(this.now, parts);
    for (const part of Object.keys(parts)) this.unsaved.add(part);
    this.onChange(this.now);
    clearTimeout(this.timer);
    this.timer = setTimeout(() => this.save(), SAVE_AFTER_MS);
  }

  async save() {
    clearTimeout(this.timer);
    if (!this.unsaved.size) return;
    const parts = [...this.unsaved];
    this.unsaved.clear();
    try {
      const { revision } = await this.ask("POST", "/brain/view", Object.fromEntries(parts.map((part) => [part, this.now[part]])));
      this.revision = revision;
    } catch {
      for (const part of parts) this.unsaved.add(part); // the next change tries again
      this.onProblem("This look could not be saved. It is lost if you close the page now.");
    }
  }
}

// ------------------------------------------------------------------ the panel

const percent = (value) => `${Math.round(value * 100)}%`;

export function makeStudio(view, { groupsNow, toast }) {
  const setLook = (look) => view.change({ look });

  function dials(look) {
    for (const { key } of DIALS) { // not drawn anew: somebody is dragging one of them
      const input = $("dials").querySelector(`[data-dial="${key}"]`);
      const value = dialOf(look, key);
      if (Number(input.value) !== value) input.value = value;
      input.setAttribute("aria-valuetext", percent(value));
      input.nextElementSibling.textContent = percent(value);
    }
  }

  draw("dials", 0, () => DIALS.map(({ key, label, low, high }) => {
    const row = element("label");
    const input = element("input");
    Object.assign(input, { type: "range", min: low, max: high, step: 0.05 });
    input.dataset.dial = key;
    input.addEventListener("input", () => setLook(withPart(view.now.look, key, Number(input.value), 1)));
    input.addEventListener("dblclick", () => setLook(withPart(view.now.look, key, 1, 1))); // back to the design
    row.append(element("span", label), input, element("output"));
    return row;
  }));

  function groups(look) {
    const all = groupsNow();
    $("studio-groups-title").hidden = !all.length;
    // Without the colours and names in the signature, or the field that somebody types in would be made anew.
    draw("studio-groups", all.map(({ name, color }) => [name, color]), () => all.map((group) => {
      const row = element("li");
      const color = element("input");
      Object.assign(color, { type: "color" });
      color.setAttribute("aria-label", `Colour of ${group.name}`);
      color.addEventListener("input", () => setLook(withGroup(view.now.look, "colors", group.name, color.value.toUpperCase(), group.color.toUpperCase())));
      const name = element("input");
      Object.assign(name, { type: "text", maxLength: 40, placeholder: group.name, autocomplete: "off", spellcheck: false });
      name.setAttribute("aria-label", `Name of ${group.name}`);
      name.addEventListener("input", () => setLook(withGroup(view.now.look, "names", group.name, name.value.trim() || group.name, group.name)));
      row.append(color, name);
      return row;
    }));
    [...$("studio-groups").children].forEach((row, index) => {
      const [color, name] = row.children;
      color.value = colorOf(look, all[index]).toLowerCase();
      const shown = shownName(look, all[index].name);
      if (document.activeElement !== name) name.value = shown === all[index].name ? "" : shown;
    });
  }

  function presets({ look, presets: saved, flat }) {
    const current = presetLook(look);
    const button = (name, isOn, choose, kind) => {
      const made = element("button", name);
      made.type = "button";
      made.dataset.key = `${kind}-${name}`;
      made.setAttribute("aria-pressed", String(isOn));
      made.addEventListener("click", choose);
      return made;
    };
    const isStarter = (preset) => sameLook(presetLook(applyPreset(look, preset.look, true)), current);
    const isSaved = (preset) => sameLook(preset.look, current) && preset.flat === flat;
    draw("starters", [STARTERS.map(isStarter)], () => STARTERS.map((preset) => {
      const item = element("li");
      item.append(button(preset.name, isStarter(preset), () => setLook(applyPreset(view.now.look, preset.look, true)), "starter"));
      return item;
    }));
    draw("presets", [saved.map((preset) => [preset, isSaved(preset)])], () => saved.map((preset) => {
      const item = element("li");
      const remove = button("×", false, () => {
        const before = view.now.presets;
        view.change({ presets: before.filter((other) => other.name !== preset.name) });
        toast(`“${preset.name}” is gone.`, () => view.change({ presets: before }));
      }, `remove-${preset.name}`);
      remove.removeAttribute("aria-pressed");
      remove.setAttribute("aria-label", `Delete the look ${preset.name}`);
      const choose = () => view.change({ look: applyPreset(view.now.look, preset.look), flat: preset.flat });
      item.append(button(preset.name, isSaved(preset), choose, "saved"), remove);
      return item;
    }));
  }

  $("preset-save").addEventListener("submit", (event) => {
    event.preventDefault();
    const name = $("preset-name").value.trim();
    if (!name) return;
    const others = view.now.presets.filter((preset) => preset.name.toLowerCase() !== name.toLowerCase());
    if (others.length >= 12) {
      toast("Twelve looks are the most. Delete one first.");
      return;
    }
    view.change({ presets: [...others, { name, flat: view.now.flat, look: presetLook(view.now.look) }] });
    $("preset-name").value = "";
    toast(`Saved as “${name}”.`);
  });

  $("look-reset").addEventListener("click", () => {
    const before = view.now.look;
    setLook({});
    toast("Back to the original look.", () => setLook(before));
  });

  $("places-reset").addEventListener("click", () => {
    const mode = view.now.flat ? "2d" : "3d";
    const before = view.now.places;
    view.change({ places: { ...before, [mode]: {} } });
    toast(`Every memory is back in its place in ${mode.toUpperCase()}.`, () => view.change({ places: before }));
  });

  return function drawStudio() {
    dials(view.now.look);
    groups(view.now.look);
    presets(view.now);
    $("look-reset").disabled = sameLook(view.now.look, {});
    $("places-reset").disabled = !Object.keys(view.now.places[view.now.flat ? "2d" : "3d"]).length;
  };
}
