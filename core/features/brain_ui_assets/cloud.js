// The 3D cloud: lit points are memories, the dim ones around them only fill the shape. It knows nothing of the page
// around it; app.js gives it the data and hears about hovers and clicks.
import * as THREE from "./three.module.min.js";
import {
  ambientAlpha, clamp, createdMs, hexToRgb, litSize, lobeView, pointInBall, seededRandom, shadeOf, usedRecently,
} from "./logic.mjs";

const AMBIENT = 800;
const SHAPE = [1, 0.72, 0.72]; // semi-axes of the ellipsoid. The server's places are in a ball of radius 1, so they fit in too
const SCALE = 0.7; // of the ellipsoid: about 65% of the window's height, seen from the start
const DISTANCE = { start: 1.9, min: 0.6, max: 2.2 };
const ORBIT_SPEED = 0.02; // rad/s
const RESUME_MS = 6000;
const HOME = { theta: 0.35, phi: 1.36, distance: DISTANCE.start, x: 0, y: 0, z: 0 }; // x, y, z: what the camera looks at
const CLOSE_UP = 0.75; // distance to a memory that was searched for
const FLIGHT_MS = 400;
const LOBE_FLIGHT_MS = 900; // to a person and back
const LIGHT_MS = 800; // along an edge
const FADE_MS = 1200;
const ARRIVE_MS = 450;
const ARRIVE_STEP_MS = 40;
const ARRIVE_ALL_MS = 4000; // with many memories the steps are shorter
const PULSE_MS = 1200;
const BIRTH_MS = 1600;
const SWEEP_MS = 1500;
const LENS_PX = 120;
const HOVER_PX = 14;
const CLICK_PX = 5;
const MAX_LABELS = 28;
const FLOWN = Object.keys(HOME);
const EASED = ["theta", "phi", "distance", "shift"];
const EASED_SPEED = [14, 14, 9, 5];
const UNIT = 0.1; // attribute sizes per size in the design (1.2 to 2.5)

const POINT_VERTEX = `
attribute vec3 aColor;
attribute float aSize, aAlpha, aGlow, aPulse, aPhase;
uniform float uTime, uGain, uSweep, uPixels, uDrift, uFade, uBloom;
uniform vec3 uShape;
varying vec3 vColor;
varying float vAlpha, vGlow, vPulse;
void main() {
  vec3 at = position * uShape;
  at += uDrift * length(position) * vec3(sin(uTime * 0.21 + aPhase), sin(uTime * 0.17 + aPhase * 2.3), cos(uTime * 0.19 + aPhase * 1.7));
  vec4 seen = modelViewMatrix * vec4(at, 1.0);
  gl_Position = projectionMatrix * seen;
  float away = max(-seen.z, 0.01);
  gl_PointSize = min(aSize * (1.0 + 0.45 * uBloom) * uPixels / away, uPixels * 0.7);
  float fromSweep = (gl_Position.x / gl_Position.w - uSweep) * 3.0;
  vColor = aColor;
  vAlpha = aAlpha * uFade * uGain * (1.0 + 1.5 * exp(-fromSweep * fromSweep)) * smoothstep(0.03, 0.3, away);
  vGlow = aGlow;
  vPulse = aPulse;
}`;
const POINT_FRAGMENT = `
uniform sampler2D uSprite;
uniform float uBloom;
varying vec3 vColor;
varying float vAlpha, vGlow, vPulse;
void main() {
  float light = texture2D(uSprite, gl_PointCoord).r;
  vec3 color = mix(vColor, vec3(0.749, 0.957, 1.0), vPulse * 0.7);
  color = mix(color, vec3(0.961, 0.969, 1.0), smoothstep(0.55, 1.0, light) * 0.75);
  gl_FragColor = vec4(color * light * (1.0 + (vGlow + vPulse + uBloom) * (1.0 - light)), min(vAlpha, 1.6));
}`;
const EDGE_VERTEX = `
attribute float aAlpha, aPulse;
uniform float uGain, uSweep;
varying float vAlpha, vPulse;
void main() {
  vec4 seen = modelViewMatrix * vec4(position, 1.0);
  gl_Position = projectionMatrix * seen;
  float fromSweep = (gl_Position.x / gl_Position.w - uSweep) * 3.0;
  vAlpha = aAlpha * uGain * (1.0 + 1.5 * exp(-fromSweep * fromSweep)) * smoothstep(0.03, 0.3, -seen.z);
  vPulse = aPulse;
}`;
const EDGE_FRAGMENT = `
varying float vAlpha, vPulse;
void main() { gl_FragColor = vec4(mix(vec3(0.961, 0.969, 1.0), vec3(0.749, 0.957, 1.0), vPulse), vAlpha); }`;

function sprite() { // white core, then a halo that fades to black; black adds nothing
  const canvas = document.createElement("canvas");
  canvas.width = canvas.height = 128;
  const context = canvas.getContext("2d");
  const light = context.createRadialGradient(64, 64, 0, 64, 64, 64);
  for (const [at, value] of [[0, 255], [0.1, 250], [0.18, 150], [0.3, 62], [0.5, 20], [0.75, 5], [1, 0]]) {
    light.addColorStop(at, `rgb(${value}, ${value}, ${value})`);
  }
  context.fillStyle = light;
  context.fillRect(0, 0, 128, 128);
  return new THREE.CanvasTexture(canvas);
}

function geometryOf(count, sizes) {
  const geometry = new THREE.BufferGeometry();
  for (const [name, size] of Object.entries(sizes)) {
    const attribute = new THREE.BufferAttribute(new Float32Array(count * size), size);
    geometry.setAttribute(name, attribute.setUsage(THREE.DynamicDrawUsage));
  }
  return geometry;
}

function starColor(node, color) { // the speaker's; a core memory is nearly white, with a trace of it
  const own = hexToRgb(color);
  return node.importance >= 4 ? own.map((value, i) => value * 0.45 + [0.961, 0.969, 1][i] * 0.55) : own;
}

const POINT_ATTRIBUTES = { position: 3, aColor: 3, aSize: 1, aAlpha: 1, aGlow: 1, aPulse: 1, aPhase: 1 };

function ambientGeometry() { // a ball of radius 1 that fades towards its rim; the shader stretches it
  const random = seededRandom(20261223);
  const geometry = geometryOf(AMBIENT, POINT_ATTRIBUTES);
  const { position, aColor, aSize, aAlpha, aPhase } = geometry.attributes;
  for (let i = 0; i < AMBIENT; i += 1) {
    const { at, r } = pointInBall(random);
    position.setXYZ(i, ...at);
    const cold = random() * 0.14;
    aColor.setXYZ(i, 1 - cold, 1 - cold * 0.5, 1);
    aSize.setX(i, UNIT * (1.1 + 1.3 * random() ** 3));
    aAlpha.setX(i, ambientAlpha(r));
    aPhase.setX(i, random() * 2 * Math.PI);
  }
  return geometry;
}

const byWeight = (a, b) => b.size - a.size || a.index - b.index;

const labelsTouch = (a, b) => a.labelX <= b.labelX + b.labelWidth && b.labelX <= a.labelX + a.labelWidth
  && Math.abs(a.labelY - b.labelY) <= 16;

export class Cloud {
  // Throws if there is no WebGL. `labels` is an element over the canvas; the callbacks get a node id or null.
  constructor(canvas, labels, { onHover, onSelect }) {
    this.canvas = canvas;
    this.labels = labels;
    this.onHover = onHover;
    this.onSelect = onSelect;
    this.renderer = new THREE.WebGLRenderer({ canvas, antialias: true, alpha: true, powerPreference: "high-performance" });
    this.renderer.setClearColor(0x000000, 1);
    this.scene = new THREE.Scene();
    this.world = new THREE.Group();
    this.scene.add(this.world);
    this.camera = new THREE.PerspectiveCamera(45, 1, 0.01, 20);

    this.uniforms = {
      uTime: { value: 0 }, uGain: { value: 1 }, uSweep: { value: -9 }, uPixels: { value: 300 }, uSprite: { value: sprite() }, uBloom: { value: 0 },
    };
    const points = (geometry, shape, drift) => {
      const made = new THREE.Points(geometry, new THREE.ShaderMaterial({
        uniforms: { ...this.uniforms, uShape: { value: shape }, uDrift: { value: drift }, uFade: { value: 1 } },
        vertexShader: POINT_VERTEX, fragmentShader: POINT_FRAGMENT,
        blending: THREE.AdditiveBlending, transparent: true, depthTest: false, depthWrite: false,
      }));
      made.frustumCulled = false; // its bounds would have to follow the moving points
      this.world.add(made);
      return made;
    };
    this.ambient = points(ambientGeometry(), new THREE.Vector3(...SHAPE), 0.02);
    this.lit = points(geometryOf(1, POINT_ATTRIBUTES), new THREE.Vector3(1, 1, 1), 0);
    this.lines = new THREE.LineSegments(geometryOf(2, { position: 3, aAlpha: 1, aPulse: 1 }), new THREE.ShaderMaterial({
      uniforms: { uGain: this.uniforms.uGain, uSweep: this.uniforms.uSweep },
      vertexShader: EDGE_VERTEX, fragmentShader: EDGE_FRAGMENT,
      blending: THREE.AdditiveBlending, transparent: true, depthTest: false, depthWrite: false,
    }));
    this.lines.frustumCulled = false;
    this.world.add(this.lines);
    this.lights = points(geometryOf(1, POINT_ATTRIBUTES), new THREE.Vector3(1, 1, 1), 0); // that travel along the edges
    this.lights.geometry.setDrawRange(0, 0);
    this.lights.visible = false;
    this.lit.geometry.setDrawRange(0, 0);
    this.lines.geometry.setDrawRange(0, 0);

    this.stars = new Map(); // node id -> what is drawn for it
    this.starList = []; // the same ones, for the loops of a frame
    this.edges = []; // [{a, b, own, sentAt, sentFrom}]: its two stars, its alpha, and the light on it
    this.lastLight = -Infinity;
    this.near = new Map(); // node id -> ids of its neighbours
    this.found = null; // ids that match the search, or null
    this.person = null; // speaker_id of the only one who is not dimmed, or null
    this.cutoff = Infinity; // ms; memories from after it are dimmed
    this.bloom = 0;
    this.hovered = null;
    this.selected = null;
    this.sweepFrom = -Infinity;
    this.view = { ...HOME, shift: 0 };
    this.goal = { ...this.view };
    this.flight = null;
    this.arrived = false; // whether there was data before
    this.started = performance.now();
    this.spin = 0;
    this.pausedUntil = 0;
    this.pointers = new Map();
    this.cursor = null; // {x, y} in CSS pixels
    this.showLabels = false;
    this.labelPool = [];
    this.ranked = []; // both are filled again in each frame
    this.taken = [];
    this.why = { unmatched: false, others: false, later: false }; // filled again for each star
    this.isStill = false;
    this.passed = 0; // seconds since the last frame
    this.scratch = new THREE.Vector3();
    this.target = new THREE.Vector3();
    this.still = window.matchMedia("(prefers-reduced-motion: reduce)");

    this.resize();
    window.addEventListener("resize", () => this.resize());
    this.listen();
    this.last = performance.now();
    this.renderer.setAnimationLoop((now) => this.frame(now));
  }

  // ---------------------------------------------------------------- what app.js calls

  setData(nodes, edges, colors, added) { // `added`: ids that are new since the last call, and light up
    const now = performance.now();
    const fresh = new Set(added);
    const arrival = this.arrived ? new Map() : this.arrivals(nodes, now);
    this.arrived = true;
    const stars = new Map();
    nodes.forEach((node, index) => {
      const known = this.stars.get(node.id);
      const recent = usedRecently(node);
      stars.set(node.id, {
        id: node.id, node, index, time: createdMs(node) ?? -Infinity, goal: node.pos.map((value, axis) => value * SHAPE[axis]),
        at: known ? known.at : node.pos.map((value, axis) => value * SHAPE[axis]),
        arrives: known ? known.arrives : arrival.get(node.id) ?? -Infinity, present: known ? known.present : 1,
        color: starColor(node, colors.get(node.speaker_id)),
        size: UNIT * litSize(node), alpha: recent ? 1 : 0.9,
        glow: Math.min(1, node.retrieve_count / 8) * 0.6 + (recent ? 0.5 : 0),
        pulse: known ? known.pulse : -Infinity, born: known ? known.born : fresh.has(node.id) ? now : -Infinity,
        shade: known ? known.shade : 1, grow: known ? known.grow : 1, x: 0, y: 0, depth: 0, pixels: 0, pulsing: 0,
        labelX: 0, labelY: 0, labelWidth: node.label.length * 5.8,
      });
    });
    this.stars = stars;
    this.starList = [...stars.values()];

    const shown = edges.filter((edge) => stars.has(edge.from) && stars.has(edge.to));
    this.edges = shown.map((edge) => {
      const weight = clamp(edge.weight ?? 1, 0, 1);
      const own = edge.type === "relation" ? 0.16 + 0.04 * weight : 0.08 + 0.02 * weight;
      return { a: stars.get(edge.from), b: stars.get(edge.to), own, sentAt: -Infinity, sentFrom: null };
    });
    this.near = new Map(nodes.map((node) => [node.id, new Set()]));
    for (const { from, to } of shown) {
      this.near.get(from).add(to);
      this.near.get(to).add(from);
    }
    if (this.lit.geometry.attributes.position.count < nodes.length) {
      this.lit.geometry.dispose();
      this.lit.geometry = geometryOf(nodes.length + 50, POINT_ATTRIBUTES);
    }
    if (this.lines.geometry.attributes.position.count < 2 * this.edges.length) {
      this.lines.geometry.dispose();
      this.lines.geometry = geometryOf(2 * this.edges.length + 100, { position: 3, aAlpha: 1, aPulse: 1 });
    }
    if (this.lights.geometry.attributes.position.count < this.edges.length) {
      this.lights.geometry.dispose();
      this.lights.geometry = geometryOf(this.edges.length + 50, POINT_ATTRIBUTES);
    }
    this.lit.geometry.setDrawRange(0, nodes.length);
    this.lines.geometry.setDrawRange(0, 2 * this.edges.length);
    if (!stars.has(this.hovered)) this.hover(null);
  }

  arrivals(nodes, now) { // when each one appears after the page was opened: from the middle outwards
    const step = Math.min(ARRIVE_STEP_MS, ARRIVE_ALL_MS / Math.max(1, nodes.length));
    const ordered = [...nodes].sort((a, b) => Math.hypot(...a.pos) - Math.hypot(...b.pos));
    return new Map(ordered.map((node, order) => [node.id, now + order * step]));
  }

  flyTo(id) { // a memory that was searched for, seen from close by
    const star = this.stars.get(id);
    if (star) this.fly({ ...this.goal, x: star.goal[0], y: star.goal[1], z: star.goal[2], distance: CLOSE_UP });
  }

  flyHome() { // to the whole cloud, or to the person who is in focus
    const lobe = this.person === null ? [] : this.starList.filter((star) => star.node.speaker_id === this.person);
    if (lobe.length) {
      this.fly({ ...this.goal, ...lobeView(lobe.map((star) => star.goal)) }, LOBE_FLIGHT_MS);
      return;
    }
    const turns = 2 * Math.PI * Math.round((this.goal.theta - HOME.theta) / (2 * Math.PI)); // not back through all of them
    this.fly({ ...HOME, theta: HOME.theta + turns });
  }

  fly(to, ms = FLIGHT_MS) {
    this.flight = { from: { ...this.view }, to, start: performance.now(), ms };
    this.rest();
  }

  setMatches(ids) { this.found = ids; }

  setPerson(speakerId) { // null = everybody
    if (speakerId === this.person) return;
    this.person = speakerId;
    this.flyHome();
  }

  setCutoff(ms) { this.cutoff = ms; }

  setBloom(on) { this.bloom = on ? 1 : 0; }

  setSelected(id) { this.selected = id; }

  setShift(share) { this.goal.shift = share; } // how far right of the middle, as a share of the width

  setLabels(on) { this.showLabels = on; }

  pulse(ids) {
    if (this.still.matches) return;
    const now = performance.now();
    for (const id of ids) if (this.stars.has(id)) this.stars.get(id).pulse = now;
  }

  recall(ids) { // a memory was used: it lights up, and a light runs from it along each of its edges
    this.pulse(ids);
    if (this.still.matches || !ids.length) return;
    const now = performance.now();
    const from = new Set(ids);
    for (const edge of this.edges) {
      const start = from.has(edge.a.id) ? edge.a : from.has(edge.b.id) ? edge.b : null;
      if (!start) continue;
      edge.sentAt = this.lastLight = now;
      edge.sentFrom = start;
    }
  }

  sweep() { if (!this.still.matches) this.sweepFrom = performance.now(); }

  // ---------------------------------------------------------------- pointer

  resize() {
    this.width = Math.max(1, window.innerWidth);
    this.height = Math.max(1, window.innerHeight);
    const ratio = Math.min(window.devicePixelRatio || 1, 1.5);
    this.renderer.setPixelRatio(ratio);
    this.renderer.setSize(this.width, this.height, false);
    this.camera.aspect = this.width / this.height;
    this.uniforms.uPixels.value = 300 * ratio * clamp(this.height / 900, 0.75, 1.5);
    this.world.scale.setScalar(Math.min(SCALE, 0.72 * this.camera.aspect)); // a narrow window: as wide as fits
  }

  rest() { this.pausedUntil = performance.now() + RESUME_MS; }

  listen() {
    const canvas = this.canvas;
    let travelled = 0;
    let gap = 0; // between two fingers
    const land = () => { // whoever takes hold of the camera ends its flight where it is
      if (this.flight) this.goal = { ...this.view, shift: this.goal.shift };
      this.flight = null;
    };
    const place = (event) => ({ x: event.clientX, y: event.clientY });
    canvas.addEventListener("pointerdown", (event) => {
      if (event.button !== 0) return;
      land();
      if (this.pointers.size === 0) travelled = 0;
      this.pointers.set(event.pointerId, place(event));
      canvas.setPointerCapture(event.pointerId);
      gap = 0;
    });
    canvas.addEventListener("pointermove", (event) => {
      this.cursor = event.pointerType === "touch" ? null : place(event);
      const before = this.pointers.get(event.pointerId);
      if (!before) return;
      const now = place(event);
      this.pointers.set(event.pointerId, now);
      travelled += Math.hypot(now.x - before.x, now.y - before.y);
      if (this.pointers.size === 2) {
        const [a, b] = [...this.pointers.values()];
        const wide = Math.hypot(a.x - b.x, a.y - b.y);
        if (gap) this.zoom(gap / Math.max(wide, 1));
        gap = wide;
      } else if (travelled > CLICK_PX) {
        this.goal.theta -= (now.x - before.x) * 0.005;
        this.goal.phi = clamp(this.goal.phi - (now.y - before.y) * 0.005, 0.25, Math.PI - 0.25);
      }
    });
    const release = (event, clicked) => {
      if (!this.pointers.delete(event.pointerId)) return;
      gap = 0;
      this.rest();
      if (clicked && this.pointers.size === 0 && travelled <= CLICK_PX) this.onSelect(this.pick(place(event), 22));
    };
    canvas.addEventListener("pointerup", (event) => release(event, true));
    canvas.addEventListener("pointercancel", (event) => release(event, false));
    canvas.addEventListener("pointerleave", () => { this.cursor = null; });
    canvas.addEventListener("wheel", (event) => {
      event.preventDefault();
      land();
      const pixels = event.deltaMode === 1 ? event.deltaY * 33 : event.deltaY;
      this.zoom(Math.exp(clamp(pixels, -240, 240) * 0.0009));
      this.rest();
    }, { passive: false });
  }

  zoom(factor) { this.goal.distance = clamp(this.goal.distance * factor, DISTANCE.min, DISTANCE.max); }

  isShown(star) { // not dimmed by the search, a person in focus or the timeline
    return (this.found === null || this.found.has(star.id)) && star.time <= this.cutoff
      && (this.person === null || star.node.speaker_id === this.person);
  }

  pick(place, within) { // the memory closest to a place on the screen
    let best = null;
    let least = Infinity;
    for (let i = 0; i < this.starList.length; i += 1) {
      const star = this.starList[i];
      if (star.depth <= 0 || !this.isShown(star)) continue;
      const away = Math.hypot(star.x - place.x, star.y - place.y);
      if (away < least && away <= Math.max(within, star.pixels * 0.2)) {
        best = star.id;
        least = away;
      }
    }
    return best;
  }

  hover(id) {
    if (id === this.hovered) return;
    this.hovered = id;
    this.canvas.classList.toggle("pointing", id !== null);
    this.onHover(id);
  }

  // ---------------------------------------------------------------- one frame. No new objects for each star or edge in here

  ease(speed) { return this.isStill ? 1 : 1 - Math.exp(-speed * this.passed); }

  frame(now) {
    this.passed = Math.min(0.1, (now - this.last) / 1000);
    this.last = now;
    const still = this.isStill = this.still.matches;
    this.moveCamera(now);

    if (this.hovered !== null || this.pointers.size) this.rest();
    this.uniforms.uTime.value = still ? 0 : now / 1000;
    this.uniforms.uGain.value = still ? 1 : 1 + 0.06 * Math.sin(2 * Math.PI * 0.15 * (now / 1000));
    this.uniforms.uBloom.value += (this.bloom - this.uniforms.uBloom.value) * this.ease(6);
    const swept = (now - this.sweepFrom) / SWEEP_MS;
    this.uniforms.uSweep.value = swept < 1 && !still ? -2 + 4 * swept : -9;
    this.ambient.material.uniforms.uFade.value = still ? 1 : clamp((now - this.started) / FADE_MS, 0, 1);

    this.drawStars(now);
    this.drawEdges();
    this.drawLights(now);
    this.hover(this.cursor && !this.pointers.size ? this.pick(this.cursor, HOVER_PX) : null);
    this.drawLabels();
    this.renderer.render(this.scene, this.camera);
  }

  moveCamera(now) {
    const still = this.isStill;
    const { view, goal } = this;
    const turning = !still && this.pointers.size === 0 && now >= this.pausedUntil;
    this.spin += ((turning ? ORBIT_SPEED : 0) - this.spin) * this.ease(turning ? 1.5 : 8);
    goal.theta += this.spin * this.passed;
    if (this.flight) {
      const { from, to, start, ms } = this.flight;
      const flown = still ? 1 : clamp((now - start) / ms, 0, 1);
      const share = flown * flown * (3 - 2 * flown);
      for (let i = 0; i < FLOWN.length; i += 1) {
        const part = FLOWN[i];
        view[part] = goal[part] = from[part] + (to[part] - from[part]) * share;
      }
      if (flown === 1) this.flight = null;
    }
    for (let i = 0; i < EASED.length; i += 1) view[EASED[i]] += (goal[EASED[i]] - view[EASED[i]]) * this.ease(EASED_SPEED[i]);
    const target = this.target.set(view.x, view.y, view.z).multiplyScalar(this.world.scale.x);
    this.camera.position.setFromSphericalCoords(view.distance, view.phi, view.theta).add(target);
    this.camera.lookAt(target);
    // Moves the picture and not the target: the cloud stays in its place while the camera goes around it.
    this.camera.setViewOffset(this.width, this.height, -view.shift * this.width, 0, this.width, this.height);
    this.camera.updateMatrixWorld();
    this.world.updateMatrixWorld();
  }

  drawStars(now) {
    const { position, aColor, aSize, aAlpha, aGlow, aPulse } = this.lit.geometry.attributes;
    const still = this.isStill;
    const focus = this.hovered ?? this.selected;
    const near = focus === null ? undefined : this.near.get(focus);
    const cssPixels = this.uniforms.uPixels.value / this.renderer.getPixelRatio();
    const glide = this.ease(3);
    const dim = this.ease(9);
    const swell = this.ease(14);
    const why = this.why;
    for (let i = 0; i < this.starList.length; i += 1) {
      const star = this.starList[i];
      const { id, at, goal, index } = star;
      for (let axis = 0; axis < 3; axis += 1) at[axis] += (goal[axis] - at[axis]) * glide;

      const seen = this.scratch.set(at[0], at[1], at[2]).applyMatrix4(this.world.matrixWorld)
        .applyMatrix4(this.camera.matrixWorldInverse);
      star.depth = -seen.z;
      seen.applyMatrix4(this.camera.projectionMatrix);
      star.x = (seen.x * 0.5 + 0.5) * this.width;
      star.y = (0.5 - seen.y * 0.5) * this.height;

      why.unmatched = this.found !== null && !this.found.has(id);
      why.others = this.person !== null && star.node.speaker_id !== this.person;
      why.later = star.time > this.cutoff;
      const apart = near !== undefined && id !== focus && !near.has(id);
      const shade = shadeOf(why, !apart ? 1 : this.hovered === null ? 0.7 : 0.5);
      star.shade += (shade - star.shade) * dim;
      const grow = id === this.hovered ? 1.4 : id === this.selected ? 1.3 : 1;
      star.grow += (grow - star.grow) * swell;

      const pulsed = (now - star.pulse) / PULSE_MS;
      star.pulsing = pulsed >= 0 && pulsed < 1 && !still ? Math.sin(Math.PI * pulsed) : 0;
      const age = still ? 1 : Math.min(1, (now - star.born) / BIRTH_MS);
      const burst = age < 1 ? Math.sin(Math.PI * age) : 0;
      const come = still ? 1 : clamp((now - star.arrives) / ARRIVE_MS, 0, 1);
      star.present = 1 - (1 - come) ** 3;
      let lens = 0;
      if (this.cursor) {
        const away = Math.max(0, 1 - Math.hypot(star.x - this.cursor.x, star.y - this.cursor.y) / LENS_PX);
        lens = away * away * (3 - 2 * away);
      }

      const size = star.size * star.present * star.grow * (1 + 0.6 * star.pulsing) * (1 + 0.9 * burst) * (1 + 0.25 * lens);
      star.pixels = (size * cssPixels) / Math.max(star.depth, 0.01);
      position.setXYZ(index, at[0], at[1], at[2]);
      aColor.setXYZ(index, star.color[0], star.color[1], star.color[2]);
      aSize.setX(index, size);
      aAlpha.setX(index, star.alpha * star.shade * star.present * age * age * (1 + 0.5 * star.pulsing));
      aGlow.setX(index, star.glow);
      aPulse.setX(index, Math.max(star.pulsing, burst * 0.7));
    }
    position.needsUpdate = aColor.needsUpdate = aSize.needsUpdate = aAlpha.needsUpdate = aGlow.needsUpdate = aPulse.needsUpdate = true;
  }

  drawEdges() {
    const { position, aAlpha, aPulse } = this.lines.geometry.attributes;
    const focus = this.hovered ?? this.selected;
    for (let i = 0; i < this.edges.length; i += 1) {
      const { a, b, own } = this.edges[i];
      const pulsing = Math.max(a.pulsing, b.pulsing);
      const touched = a.id === focus || b.id === focus ? 1.6 : 1;
      const alpha = own * touched * (1 + pulsing) * Math.min(a.shade, b.shade) * Math.min(a.present, b.present);
      position.setXYZ(2 * i, a.at[0], a.at[1], a.at[2]);
      position.setXYZ(2 * i + 1, b.at[0], b.at[1], b.at[2]);
      aAlpha.setX(2 * i, alpha);
      aAlpha.setX(2 * i + 1, alpha);
      aPulse.setX(2 * i, pulsing);
      aPulse.setX(2 * i + 1, pulsing);
    }
    position.needsUpdate = aAlpha.needsUpdate = aPulse.needsUpdate = true;
  }

  drawLights(now) { // all of them are one Points object, which is not drawn at all while there are none
    const running = !this.isStill && now - this.lastLight < LIGHT_MS;
    this.lights.visible = running;
    if (!running) return;
    const { position, aColor, aSize, aAlpha, aGlow } = this.lights.geometry.attributes;
    let count = 0;
    for (let i = 0; i < this.edges.length; i += 1) {
      const { a, b, sentAt, sentFrom } = this.edges[i];
      const gone = (now - sentAt) / LIGHT_MS;
      if (gone < 0 || gone >= 1) continue;
      const to = sentFrom === a ? b : a;
      const way = gone * gone * (3 - 2 * gone);
      position.setXYZ(
        count, sentFrom.at[0] + (to.at[0] - sentFrom.at[0]) * way, sentFrom.at[1] + (to.at[1] - sentFrom.at[1]) * way,
        sentFrom.at[2] + (to.at[2] - sentFrom.at[2]) * way,
      );
      aColor.setXYZ(count, 0.749, 0.957, 1);
      aSize.setX(count, UNIT * 1.5);
      aAlpha.setX(count, Math.min(1, 4 * Math.sin(Math.PI * gone)) * Math.min(a.shade, b.shade));
      aGlow.setX(count, 1);
      count += 1;
    }
    this.lights.geometry.setDrawRange(0, count);
    position.needsUpdate = aColor.needsUpdate = aSize.needsUpdate = aAlpha.needsUpdate = aGlow.needsUpdate = true;
  }

  drawLabels() { // the most important ones that do not cover each other
    const { ranked, taken } = this;
    ranked.length = taken.length = 0;
    if (this.showLabels) {
      for (let i = 0; i < this.starList.length; i += 1) {
        const star = this.starList[i];
        if (star.depth > 0.1 && this.isShown(star)) ranked.push(star);
      }
      ranked.sort(byWeight);
      for (let i = 0; i < ranked.length && taken.length < MAX_LABELS; i += 1) {
        const star = ranked[i];
        star.labelX = star.x + 10;
        star.labelY = star.y - 7;
        let free = true;
        for (let k = 0; k < taken.length && free; k += 1) free = !labelsTouch(star, taken[k]);
        if (free) taken.push(star);
      }
    }
    while (this.labelPool.length < taken.length) {
      const label = document.createElement("span");
      this.labels.append(label);
      this.labelPool.push(label);
    }
    for (let i = 0; i < this.labelPool.length; i += 1) {
      const label = this.labelPool[i];
      const star = taken[i];
      if (label.hidden !== !star) label.hidden = !star;
      if (!star) continue;
      if (label.textContent !== star.node.label) label.textContent = star.node.label;
      label.style.transform = `translate(${star.labelX.toFixed(1)}px, ${star.labelY.toFixed(1)}px)`;
    }
  }
}
