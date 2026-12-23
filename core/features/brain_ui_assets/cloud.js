// The 3D cloud: lit points are memories, the dim ones around them only fill the shape. It knows nothing of the page
// around it; app.js gives it the data and hears about hovers and clicks.
import * as THREE from "./three.module.min.js";
import { ambientAlpha, clamp, hexToRgb, litSize, pointInBall, seededRandom, usedRecently } from "./logic.mjs";

const AMBIENT = 800;
const SHAPE = [1, 0.72, 0.72]; // semi-axes of the ellipsoid. The server's places are in a ball of radius 1, so they fit in too
const SCALE = 0.7; // of the ellipsoid: about 65% of the window's height, seen from the start
const DISTANCE = { start: 1.9, min: 0.6, max: 2.2 };
const ORBIT_SPEED = 0.02; // rad/s
const RESUME_MS = 6000;
const HOME = { theta: 0.35, phi: 1.36, distance: DISTANCE.start, x: 0, y: 0, z: 0 }; // x, y, z: what the camera looks at
const CLOSE_UP = 0.75; // distance to a memory that was searched for
const FLIGHT_MS = 400;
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
const UNIT = 0.1; // attribute sizes per size in the design (1.2 to 2.5)

const POINT_VERTEX = `
attribute vec3 aColor;
attribute float aSize, aAlpha, aGlow, aPulse, aPhase;
uniform float uTime, uGain, uSweep, uPixels, uDrift, uFade;
uniform vec3 uShape;
varying vec3 vColor;
varying float vAlpha, vGlow, vPulse;
void main() {
  vec3 at = position * uShape;
  at += uDrift * length(position) * vec3(sin(uTime * 0.21 + aPhase), sin(uTime * 0.17 + aPhase * 2.3), cos(uTime * 0.19 + aPhase * 1.7));
  vec4 seen = modelViewMatrix * vec4(at, 1.0);
  gl_Position = projectionMatrix * seen;
  float away = max(-seen.z, 0.01);
  gl_PointSize = min(aSize * uPixels / away, uPixels * 0.7);
  float fromSweep = (gl_Position.x / gl_Position.w - uSweep) * 3.0;
  vColor = aColor;
  vAlpha = aAlpha * uFade * uGain * (1.0 + 1.5 * exp(-fromSweep * fromSweep)) * smoothstep(0.03, 0.3, away);
  vGlow = aGlow;
  vPulse = aPulse;
}`;
const POINT_FRAGMENT = `
uniform sampler2D uSprite;
varying vec3 vColor;
varying float vAlpha, vGlow, vPulse;
void main() {
  float light = texture2D(uSprite, gl_PointCoord).r;
  vec3 color = mix(vColor, vec3(0.749, 0.957, 1.0), vPulse * 0.7);
  color = mix(color, vec3(0.961, 0.969, 1.0), smoothstep(0.55, 1.0, light) * 0.75);
  gl_FragColor = vec4(color * light * (1.0 + (vGlow + vPulse) * (1.0 - light)), min(vAlpha, 1.6));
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
      uTime: { value: 0 }, uGain: { value: 1 }, uSweep: { value: -9 }, uPixels: { value: 300 }, uSprite: { value: sprite() },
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
    this.lit.geometry.setDrawRange(0, 0);
    this.lines.geometry.setDrawRange(0, 0);

    this.stars = new Map(); // node id -> what is drawn for it
    this.edges = [];
    this.near = new Map(); // node id -> ids of its neighbours
    this.found = null; // ids that match the search, or null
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
        node, index, goal: node.pos.map((value, axis) => value * SHAPE[axis]),
        at: known ? known.at : node.pos.map((value, axis) => value * SHAPE[axis]),
        arrives: known ? known.arrives : arrival.get(node.id) ?? -Infinity, present: known ? known.present : 1,
        color: starColor(node, colors.get(node.speaker_id)),
        size: UNIT * litSize(node), alpha: recent ? 1 : 0.9,
        glow: Math.min(1, node.retrieve_count / 8) * 0.6 + (recent ? 0.5 : 0),
        pulse: known ? known.pulse : -Infinity, born: known ? known.born : fresh.has(node.id) ? now : -Infinity,
        shade: known ? known.shade : 1, grow: known ? known.grow : 1, x: 0, y: 0, depth: 0, pulsing: 0,
      });
    });
    this.stars = stars;

    this.edges = edges.filter((edge) => stars.has(edge.from) && stars.has(edge.to));
    this.near = new Map(nodes.map((node) => [node.id, new Set()]));
    for (const { from, to } of this.edges) {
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

  flyHome() {
    const turns = 2 * Math.PI * Math.round((this.goal.theta - HOME.theta) / (2 * Math.PI)); // not back through all of them
    this.fly({ ...HOME, theta: HOME.theta + turns });
  }

  fly(to) {
    this.flight = { from: { ...this.view }, to, start: performance.now() };
    this.rest();
  }

  setMatches(ids) { this.found = ids; }

  setSelected(id) { this.selected = id; }

  setShift(share) { this.goal.shift = share; } // how far right of the middle, as a share of the width

  setLabels(on) { this.showLabels = on; }

  pulse(ids) {
    if (this.still.matches) return;
    const now = performance.now();
    for (const id of ids) if (this.stars.has(id)) this.stars.get(id).pulse = now;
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

  pick({ x, y }, within) { // the memory closest to a place on the screen
    let best = null;
    let least = Infinity;
    for (const [id, star] of this.stars) {
      if (star.depth <= 0 || (this.found && !this.found.has(id))) continue;
      const away = Math.hypot(star.x - x, star.y - y);
      if (away < least && away <= Math.max(within, star.pixels * 0.2)) [best, least] = [id, away];
    }
    return best;
  }

  hover(id) {
    if (id === this.hovered) return;
    this.hovered = id;
    this.canvas.classList.toggle("pointing", id !== null);
    this.onHover(id);
  }

  // ---------------------------------------------------------------- one frame

  frame(now) {
    const passed = Math.min(0.1, (now - this.last) / 1000);
    this.last = now;
    const still = this.still.matches;
    const ease = (speed) => (still ? 1 : 1 - Math.exp(-speed * passed));
    this.moveCamera(now, passed, still, ease);

    if (this.hovered !== null || this.pointers.size) this.rest();
    this.uniforms.uTime.value = still ? 0 : now / 1000;
    this.uniforms.uGain.value = still ? 1 : 1 + 0.06 * Math.sin(2 * Math.PI * 0.15 * (now / 1000));
    const swept = (now - this.sweepFrom) / SWEEP_MS;
    this.uniforms.uSweep.value = swept < 1 && !still ? -2 + 4 * swept : -9;
    this.ambient.material.uniforms.uFade.value = still ? 1 : clamp((now - this.started) / FADE_MS, 0, 1);

    this.drawStars(now, still, ease);
    this.drawEdges();
    this.hover(this.cursor && !this.pointers.size ? this.pick(this.cursor, HOVER_PX) : null);
    this.drawLabels();
    this.renderer.render(this.scene, this.camera);
  }

  moveCamera(now, passed, still, ease) {
    const turning = !still && this.pointers.size === 0 && now >= this.pausedUntil;
    this.spin += ((turning ? ORBIT_SPEED : 0) - this.spin) * ease(turning ? 1.5 : 8);
    this.goal.theta += this.spin * passed;
    if (this.flight) {
      const { from, to, start } = this.flight;
      const flown = still ? 1 : clamp((now - start) / FLIGHT_MS, 0, 1);
      const share = flown * flown * (3 - 2 * flown);
      for (const part of Object.keys(HOME)) this.view[part] = this.goal[part] = from[part] + (to[part] - from[part]) * share;
      if (flown === 1) this.flight = null;
    }
    for (const [part, speed] of [["theta", 14], ["phi", 14], ["distance", 9], ["shift", 5]]) {
      this.view[part] += (this.goal[part] - this.view[part]) * ease(speed);
    }
    const { theta, phi, distance, shift } = this.view;
    const target = this.target.set(this.view.x, this.view.y, this.view.z).multiplyScalar(this.world.scale.x);
    this.camera.position.setFromSphericalCoords(distance, phi, theta).add(target);
    this.camera.lookAt(target);
    // Moves the picture and not the target: the cloud stays in its place while the camera goes around it.
    this.camera.setViewOffset(this.width, this.height, -shift * this.width, 0, this.width, this.height);
    this.camera.updateMatrixWorld();
    this.world.updateMatrixWorld();
  }

  drawStars(now, still, ease) {
    const { position, aColor, aSize, aAlpha, aGlow, aPulse } = this.lit.geometry.attributes;
    const focus = this.hovered ?? this.selected;
    const near = focus === null ? null : this.near.get(focus);
    const cssPixels = this.uniforms.uPixels.value / this.renderer.getPixelRatio();
    for (const [id, star] of this.stars) {
      const { at, goal, index } = star;
      for (let axis = 0; axis < 3; axis += 1) at[axis] += (goal[axis] - at[axis]) * ease(3);

      const seen = this.scratch.set(at[0], at[1], at[2]).applyMatrix4(this.world.matrixWorld)
        .applyMatrix4(this.camera.matrixWorldInverse);
      star.depth = -seen.z;
      seen.applyMatrix4(this.camera.projectionMatrix);
      star.x = (seen.x * 0.5 + 0.5) * this.width;
      star.y = (0.5 - seen.y * 0.5) * this.height;

      let shade = 1;
      if (near && id !== focus && !near.has(id)) shade = this.hovered === null ? 0.7 : 0.5;
      if (this.found && !this.found.has(id)) shade = 0.15;
      star.shade += (shade - star.shade) * ease(9);
      const grow = id === this.hovered ? 1.4 : id === this.selected ? 1.3 : 1;
      star.grow += (grow - star.grow) * ease(14);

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
    for (const attribute of [position, aColor, aSize, aAlpha, aGlow, aPulse]) attribute.needsUpdate = true;
  }

  drawEdges() {
    const { position, aAlpha, aPulse } = this.lines.geometry.attributes;
    const focus = this.hovered ?? this.selected;
    this.edges.forEach((edge, index) => {
      const ends = [this.stars.get(edge.from), this.stars.get(edge.to)];
      const weight = clamp(edge.weight ?? 1, 0, 1);
      const own = edge.type === "relation" ? 0.16 + 0.04 * weight : 0.08 + 0.02 * weight;
      const pulsing = Math.max(ends[0].pulsing, ends[1].pulsing);
      const touched = edge.from === focus || edge.to === focus ? 1.6 : 1;
      const alpha = own * touched * (1 + pulsing) * Math.min(ends[0].shade, ends[1].shade) * Math.min(ends[0].present, ends[1].present);
      ends.forEach((star, end) => {
        position.setXYZ(2 * index + end, star.at[0], star.at[1], star.at[2]);
        aAlpha.setX(2 * index + end, alpha);
        aPulse.setX(2 * index + end, pulsing);
      });
    });
    for (const attribute of [position, aAlpha, aPulse]) attribute.needsUpdate = true;
  }

  drawLabels() { // the most important ones that do not cover each other
    const taken = [];
    if (this.showLabels) {
      const ranked = [...this.stars.entries()].filter(([id, star]) => star.depth > 0.1 && (!this.found || this.found.has(id)))
        .sort(([, a], [, b]) => b.size - a.size || a.index - b.index);
      for (const [, star] of ranked) {
        if (taken.length >= MAX_LABELS) break;
        const box = { x: star.x + 10, y: star.y - 7, width: star.node.label.length * 5.8, text: star.node.label };
        const free = taken.every((other) => box.x > other.x + other.width || other.x > box.x + box.width || Math.abs(box.y - other.y) > 16);
        if (free) taken.push(box);
      }
    }
    while (this.labelPool.length < taken.length) {
      const label = document.createElement("span");
      this.labels.append(label);
      this.labelPool.push(label);
    }
    this.labelPool.forEach((label, index) => {
      const box = taken[index];
      label.hidden = !box;
      if (!box) return;
      if (label.textContent !== box.text) label.textContent = box.text;
      label.style.transform = `translate(${box.x.toFixed(1)}px, ${box.y.toFixed(1)}px)`;
    });
  }
}
