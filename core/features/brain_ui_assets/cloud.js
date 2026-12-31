// The map: a dot is a memory, its colour is its group. It knows nothing of the page around it; app.js gives it the data and
// the look, and hears about hovers, clicks and dots that were dragged. Drag the background to turn it, with the right button (or
// Shift, or two fingers) to move it, and a dot to pull that one somewhere else, with Alt its whole group.
//
// 2D is the same scene: every dot lies in one plane (z = 0) and the camera looks straight at it, so dragging moves the map instead
// of turning it. Nothing else knows the difference.
import * as THREE from "./three.module.min.js";
import { clamp, createdMs, dialOf, discSize, hexToRgb, lobeView, shadeOf, shownName, usedRecently } from "./logic.mjs";

const BACKGROUND = "#0C0C0D"; // as --ground in app.css
const SHAPE = [1, 0.74, 0.74]; // the server's places are in a ball; a window is wider than high
const VIEW_ANGLE = 45; // degrees, of the camera from top to bottom
const DISTANCE = { start: 1.9, min: 0.45, max: 3.4 };
const ORBIT_SPEED = 0.025; // rad/s, until somebody takes hold of it: text is hard to read while it moves
const HOME = { theta: 0.35, phi: 1.36, distance: DISTANCE.start, x: 0, y: 0, z: 0 }; // x, y, z: what the camera looks at
const HOME_FLAT = { ...HOME, theta: 0, phi: Math.PI / 2 }; // straight from the front
const TOUR_SPEED = 0.12; // rad/s, during a recap
const REACH = 1.2; // how far from the middle it can be moved
const CLOSE_UP = 0.85; // distance to a memory that was searched for
const FLIGHT_MS = 550;
const LIGHT_MS = 800; // along an edge
const ARRIVE_MS = 450;
const ARRIVE_STEP_MS = 40;
const ARRIVE_ALL_MS = 2500; // with many memories the steps are shorter
const PULSE_MS = 1200;
const BIRTH_MS = 1600;
const SHOT_MS = 900; // a shooting star
const SHOT_EVERY_MS = [12000, 25000]; // from one to the next: any time between these
const SHOT_TAIL = 0.3; // of its way
const SHOT_DEPTH = 12; // from the camera, far behind the memories
const SHOT_COLOR = [0.8, 0.9, 1];
const COMETS = 5; // new memories that can fly in at once
const COMET_MS = 800;
const COMET_STEP_MS = 90; // they start one after the other
const COMET_TAIL = 0.28; // its tail ends where it was this share of the flight ago
const COMET_LEAD_MS = 80; // the dot begins to grow just before the comet lands
const HOVER_PX = 14;
const CLICK_PX = 5;
const MAX_LABELS = 40;
const TURN = 0.005; // rad per pixel
const FLOWN = Object.keys(HOME);
const FLOWN_SPEED = [14, 14, 10, 18, 18, 18];
const QUAD = 2.6; // the square a dot is drawn in, in diameters: the rest is for its halo

const POINT_VERTEX = `
attribute vec3 aColor;
attribute float aSize, aAlpha, aGlow, aPulse;
uniform float uRatio, uZoom, uDistance;
varying vec3 vColor;
varying float vAlpha, vGlow, vPulse, vPixels, vFar;
void main() {
  vec4 seen = modelViewMatrix * vec4(position, 1.0);
  gl_Position = projectionMatrix * seen;
  float away = max(-seen.z, 0.01);
  vPixels = aSize * uZoom / away * uRatio;
  gl_PointSize = vPixels * ${QUAD.toFixed(1)};
  vColor = aColor;
  vAlpha = aAlpha * smoothstep(0.03, 0.25, away);
  vGlow = aGlow;
  vPulse = aPulse;
  vFar = smoothstep(-0.3, 1.0, away - uDistance);
}`;
const POINT_FRAGMENT = `
uniform vec3 uGround;
uniform float uGlow;
varying vec3 vColor;
varying float vAlpha, vGlow, vPulse, vPixels, vFar;
void main() {
  float away = length(gl_PointCoord - 0.5) * vPixels * ${QUAD.toFixed(1)}; // from the middle, in pixels
  float radius = vPixels * 0.5;
  float disc = 1.0 - smoothstep(radius - 1.0, radius + 0.5, away);
  float ring = 1.0 - smoothstep(radius + 1.5, radius + 3.0, away); // sets it off from what is behind it
  float halo = pow(clamp(1.0 - (away - radius) / (radius * ${(QUAD - 1).toFixed(1)}), 0.0, 1.0), 2.0);
  vec3 color = mix(mix(vColor, vec3(1.0), 0.35 * vPulse), uGround, 0.5 * vFar);
  float around = max(halo * min(0.75, 0.3 * vGlow + 0.6 * vPulse + 0.45 * uGlow), 0.0);
  float alpha = max(max(disc, ring * 0.9), around);
  vec3 outside = mix(uGround, color, clamp(around, 0.0, 1.0) / max(alpha, 0.001));
  gl_FragColor = vec4(mix(outside, color, disc), alpha * vAlpha);
}`;
const EDGE_VERTEX = `
attribute vec3 aColor;
attribute float aAlpha;
varying vec3 vColor;
varying float vAlpha;
void main() {
  vColor = aColor;
  vec4 seen = modelViewMatrix * vec4(position, 1.0);
  gl_Position = projectionMatrix * seen;
  vAlpha = aAlpha * smoothstep(0.03, 0.3, -seen.z);
}`;
const EDGE_FRAGMENT = `
varying vec3 vColor;
varying float vAlpha;
void main() { gl_FragColor = vec4(mix(vColor, vec3(1.0), 0.15), vAlpha); }`;

function geometryOf(count, sizes) {
  const geometry = new THREE.BufferGeometry();
  for (const [name, size] of Object.entries(sizes)) {
    const attribute = new THREE.BufferAttribute(new Float32Array(count * size), size);
    geometry.setAttribute(name, attribute.setUsage(THREE.DynamicDrawUsage));
  }
  return geometry;
}

const EDGE_ATTRIBUTES = { position: 3, aColor: 3, aAlpha: 1 };
const POINT_ATTRIBUTES = { position: 3, aColor: 3, aSize: 1, aAlpha: 1, aGlow: 1, aPulse: 1 };
const inScene = (node) => node.pos.map((value, axis) => value * SHAPE[axis]);
const inPlane = (node) => [node.flat[0] * SHAPE[0], node.flat[1] * SHAPE[1], 0];
const rounded = (at) => at.map((value) => Math.round(value * 1e4) / 1e4);
const byDepth = (a, b) => b.depth - a.depth; // the nearest is drawn last, over the others
const byImportance = (a, b) => a.weight - b.weight || b.index - a.index; // in 2D all are equally near
const byWeight = (a, b) => b.weight - a.weight || a.index - b.index;

const ruler = document.createElement("canvas").getContext("2d");
const TEXT_FONT = '"Segoe UI Variable Text", "Segoe UI", system-ui, sans-serif'; // both as in app.css
const TITLE_FONT = `Bahnschrift, ${TEXT_FONT}`;
function widthOf(text, font) { // of a label, in pixels
  ruler.font = font;
  return ruler.measureText(text).width + 4;
}

const labelsTouch = (a, b, height) => a.labelX <= b.labelX + b.labelWidth && b.labelX <= a.labelX + a.labelWidth
  && Math.abs(a.labelY - b.labelY) <= height;

// Faint dust far behind the memories. It only gives depth when the map turns: no name, no meaning, and it cannot be pointed at.
const SKY_POINTS = 900;
const SKY_RADIUS = [8, 18]; // the camera sees as far as 20

function makeSky() {
  const position = new Float32Array(3 * SKY_POINTS);
  const seed = new Float32Array(SKY_POINTS);
  let last = 7; // the same sky each time
  const next = () => (last = (last * 16807) % 2147483647) / 2147483647;
  for (let i = 0; i < SKY_POINTS; i += 1) {
    const height = 2 * next() - 1;
    const turn = 2 * Math.PI * next();
    const far = SKY_RADIUS[0] + (SKY_RADIUS[1] - SKY_RADIUS[0]) * next();
    const flat = Math.sqrt(1 - height * height);
    position.set([far * flat * Math.cos(turn), far * height, far * flat * Math.sin(turn)], 3 * i);
    seed[i] = next();
  }
  const geometry = new THREE.BufferGeometry();
  geometry.setAttribute("position", new THREE.BufferAttribute(position, 3));
  geometry.setAttribute("aSeed", new THREE.BufferAttribute(seed, 1));
  const material = new THREE.ShaderMaterial({
    uniforms: { uTime: { value: 0 }, uLight: { value: 1 }, uPixels: { value: Math.min(2, window.devicePixelRatio || 1) } },
    vertexShader: `
      attribute float aSeed; uniform float uTime; uniform float uLight; uniform float uPixels; varying float vLight; varying float vSeed;
      void main() {
        gl_Position = projectionMatrix * modelViewMatrix * vec4(position, 1.0);
        gl_PointSize = uPixels * (1.6 + 2.6 * aSeed * aSeed);
        vLight = uLight * (0.28 + 0.5 * aSeed) * (0.72 + 0.28 * sin(uTime * (0.4 + aSeed) + 40.0 * aSeed));
        vSeed = aSeed;
      }`,
    fragmentShader: `
      varying float vLight; varying float vSeed;
      void main() {
        float disc = smoothstep(0.5, 0.1, length(gl_PointCoord - 0.5));
        vec3 color = mix(vec3(0.62, 0.80, 1.0), vec3(0.78, 0.70, 1.0), step(0.6, fract(vSeed * 13.0)));
        gl_FragColor = vec4(color, disc * vLight);
      }`,
    transparent: true, depthTest: false, depthWrite: false,
  });
  const sky = new THREE.Points(geometry, material);
  sky.frustumCulled = false;
  sky.renderOrder = -10;
  return sky;
}

// The shooting star and the comets. Each is a light with a tail, on a flat band that always faces the camera. The band is worked
// out in pixels, because a line in WebGL is one pixel wide and cannot get thinner towards its end.
function makeStreaks() {
  const corners = 4 * (1 + COMETS);
  const geometry = geometryOf(corners, { position: 3, aTail: 3, aColor: 3, aCorner: 2, aSize: 1, aAlpha: 1 });
  const index = [];
  for (let first = 0; first < corners; first += 4) {
    for (let i = 0; i < 4; i += 1) geometry.attributes.aCorner.setXY(first + i, i >> 1, i % 2 ? 1 : -1);
    index.push(first, first + 1, first + 2, first + 2, first + 1, first + 3);
  }
  geometry.setIndex(index);
  const material = new THREE.ShaderMaterial({
    uniforms: { uView: { value: new THREE.Vector2(1, 1) } }, // the window, in pixels
    vertexShader: `
      attribute vec3 aTail, aColor;
      attribute vec2 aCorner; // x: 0 at the end of the tail, 1 at the light; y: the side
      attribute float aSize, aAlpha;
      uniform vec2 uView;
      varying vec3 vColor;
      varying vec2 vPlace;
      varying float vReach, vSize, vAlpha;
      void main() {
        vec4 front = projectionMatrix * modelViewMatrix * vec4(position, 1.0);
        vec4 rear = projectionMatrix * modelViewMatrix * vec4(aTail, 1.0);
        vec2 head = 0.5 * uView * front.xy / max(front.w, 0.01);
        vec2 way = head - 0.5 * uView * rear.xy / max(rear.w, 0.01);
        float reach = length(way);
        way = reach > 0.01 ? way / reach : vec2(1.0, 0.0);
        float room = 5.0 * aSize; // for the glow
        vec2 place = vec2(mix(-room - reach, room, aCorner.x), room * aCorner.y); // from the light: along its way, and across
        vec2 spot = head + way * place.x + vec2(-way.y, way.x) * place.y;
        bool behind = min(front.w, rear.w) < 0.02; // the camera: all four corners go to one place outside, so nothing is drawn
        gl_Position = behind ? vec4(2.0, 2.0, 2.0, 1.0) : vec4(2.0 * spot / uView, 0.0, 1.0);
        vColor = aColor;
        vPlace = place;
        vReach = reach;
        vSize = aSize;
        vAlpha = aAlpha;
      }`,
    fragmentShader: `
      varying vec3 vColor;
      varying vec2 vPlace;
      varying float vReach, vSize, vAlpha;
      void main() {
        float near = clamp(1.0 + vPlace.x / max(vReach, 1.0), 0.0, 1.0); // 1 at the light, 0 at the end of the tail
        float wide = vSize * (0.15 + 0.6 * near) + 0.75;
        float tail = (1.0 - smoothstep(0.0, wide, abs(vPlace.y))) * near * near * (1.0 - smoothstep(0.0, vSize, vPlace.x));
        float away = length(vPlace) / vSize;
        float light = min(1.0, exp(-1.2 * away * away) + 0.3 * exp(-0.3 * away * away));
        gl_FragColor = vec4(mix(vColor, vec3(1.0), 0.7 * light), max(0.8 * tail, light) * vAlpha);
      }`,
    transparent: true, depthTest: false, depthWrite: false, side: THREE.DoubleSide,
  });
  const streaks = new THREE.Mesh(geometry, material);
  streaks.frustumCulled = false;
  streaks.renderOrder = -5; // over the sky, behind the lines and the dots
  streaks.visible = false;
  return streaks;
}

const smooth = (share) => share * share * (3 - 2 * share);

export class Cloud {
  // Throws if there is no WebGL. `labels` is an element over the canvas; the first two callbacks get a node id or null. `onArrange`
  // gets "3d" or "2d" and where the memories are that were just dragged: {id: [x, y, z]}, or [x, y] in 2D.
  constructor(canvas, labels, { onHover, onSelect, onArrange }) {
    this.canvas = canvas;
    this.labels = labels;
    this.onHover = onHover;
    this.onSelect = onSelect;
    this.onArrange = onArrange;
    this.look = {}; // see logic.mjs
    this.flat = false;
    this.places = { "3d": {}, "2d": {} }; // where somebody has put a memory, by its id
    this.afterFrame = null; // called when a frame was drawn, by a recording
    this.renderer = new THREE.WebGLRenderer({ canvas, antialias: true, alpha: true, powerPreference: "high-performance" });
    this.renderer.outputColorSpace = THREE.LinearSRGBColorSpace; // the colours are used as they are written
    const ground = hexToRgb(BACKGROUND);
    this.renderer.setClearColor(new THREE.Color(...ground), 0); // the light behind it comes from app.css
    this.scene = new THREE.Scene();
    this.world = new THREE.Group();
    this.scene.add(this.world);
    this.camera = new THREE.PerspectiveCamera(VIEW_ANGLE, 1, 0.01, 20);

    this.uniforms = {
      uRatio: { value: 1 }, uZoom: { value: DISTANCE.start }, uDistance: { value: DISTANCE.start }, uGlow: { value: 0 },
      uGround: { value: new THREE.Vector3(...ground) },
    };
    const material = (vertexShader, fragmentShader) => new THREE.ShaderMaterial({
      uniforms: this.uniforms, vertexShader, fragmentShader, transparent: true, depthTest: false, depthWrite: false,
    });
    const add = (object, order) => {
      object.frustumCulled = false; // its bounds would have to follow the moving points
      object.renderOrder = order;
      object.geometry.setDrawRange(0, 0);
      this.world.add(object);
      return object;
    };
    this.lines = add(new THREE.LineSegments(geometryOf(2, EDGE_ATTRIBUTES), material(EDGE_VERTEX, EDGE_FRAGMENT)), 0);
    this.lights = add(new THREE.Points(geometryOf(1, POINT_ATTRIBUTES), material(POINT_VERTEX, POINT_FRAGMENT)), 1); // along the edges
    this.dots = add(new THREE.Points(geometryOf(1, POINT_ATTRIBUTES), material(POINT_VERTEX, POINT_FRAGMENT)), 2);

    this.sky = makeSky();
    this.scene.add(this.sky);
    this.streaks = makeStreaks();
    this.scene.add(this.streaks);
    this.shot = { start: -Infinity, from: new THREE.Vector3(), to: new THREE.Vector3() };
    this.nextShot = -Infinity; // the first frame picks a time
    this.comets = Array.from({ length: COMETS }, () => ({ id: null, start: 0, from: new THREE.Vector3() })); // id null: it is free
    this.front = new THREE.Vector3(); // both are filled again for each streak
    this.rear = new THREE.Vector3();
    this.stars = new Map(); // node id -> what is drawn for it
    this.starList = []; // the same ones, sorted by depth in each frame
    this.edges = []; // [{a, b, own, sentAt, sentFrom}]: its two stars, its alpha, and the light on it
    this.captions = []; // the names of the groups
    this.lastLight = -Infinity;
    this.near = new Map(); // node id -> ids of its neighbours
    this.found = null; // ids that match the search, or null
    this.group = null; // the only group that is not dimmed, or null
    this.cutoff = Infinity; // ms; memories from after it are dimmed
    this.glow = 0;
    this.hovered = null;
    this.selected = null;
    this.stage = { left: 0, right: 0, bottom: 0 }; // what the page covers, in pixels; the scene is in the middle of the rest
    this.shift = { x: 0, y: 0 }; // where that middle is now
    this.view = { ...HOME };
    this.goal = { ...HOME };
    this.flight = null;
    this.arrived = false; // whether there was data before
    this.settledAt = 0; // when the last memory has appeared after that
    this.touched = false; // somebody took hold of it: it does not turn by itself any more
    this.spin = 0;
    this.pointers = new Map();
    this.held = null; // the star that is being pulled
    this.pulled = null; // the ids of all that are being pulled: it alone, or its group
    this.cursor = null; // {x, y} in CSS pixels
    this.showLabels = true;
    this.touring = null; // during a recap: which labels it shows, "groups" or "none"
    this.labelPool = [];
    this.ranked = []; // both are filled again in each frame
    this.taken = [];
    this.why = { unmatched: false, others: false, later: false }; // filled again for each star
    this.isStill = false;
    this.passed = 0; // seconds since the last frame
    this.scratch = new THREE.Vector3();
    this.target = new THREE.Vector3();
    this.right = new THREE.Vector3();
    this.up = new THREE.Vector3();
    this.still = window.matchMedia("(prefers-reduced-motion: reduce)");

    this.resize();
    window.addEventListener("resize", () => this.resize());
    this.listen();
    this.last = performance.now();
    this.renderer.setAnimationLoop((now) => this.frame(now));
  }

  // ---------------------------------------------------------------- what app.js calls

  setData(nodes, edges, groups, added) { // `groups`: name -> colour; `added`: ids that are new since the last call, and light up
    const now = performance.now();
    const fresh = new Set(added);
    const arrival = this.arrived ? new Map() : this.arrivals(nodes, now);
    const canFly = this.arrived && !this.still.matches; // not while all of them arrive
    this.arrived = true;
    const stars = new Map();
    const text = dialOf(this.look, "text");
    nodes.forEach((node, index) => {
      const known = this.stars.get(node.id);
      const place = this.placeOf(node);
      const isNew = !known && fresh.has(node.id);
      const lands = isNew && canFly ? this.sendComet(node.id, now) : null;
      const arrives = lands === null ? arrival.get(node.id) ?? -Infinity : lands - COMET_LEAD_MS;
      stars.set(node.id, {
        id: node.id, node, index, weight: node.importance, time: createdMs(node) ?? -Infinity,
        goal: place, at: known ? known.at : [...place],
        arrives: known ? known.arrives : arrives, present: known ? known.present : 1,
        color: hexToRgb(groups.get(node.group)), size: discSize(node) * dialOf(this.look, "dots"), glow: usedRecently(node) ? 1 : 0,
        pulse: known ? known.pulse : -Infinity, born: known ? known.born : isNew ? lands ?? now : -Infinity,
        shade: known ? known.shade : 1, grow: known ? known.grow : 1, x: 0, y: 0, depth: 0, pixels: 0, pulsing: 0,
        label: node.label, className: "", labelX: 0, labelY: 0, labelWidth: widthOf(node.label, `${12.5 * text}px ${TEXT_FONT}`),
      });
    });
    this.stars = stars;
    this.starList = [...stars.values()];
    this.held = this.held && (stars.get(this.held.id) ?? null);
    const named = groups.size > 1 ? [...groups.keys()] : [];
    this.captions = named.map((name, index) => ({
      members: this.starList.filter((star) => star.node.group === name), name, index,
      label: shownName(this.look, name), className: "caption", x: 0, y: 0, shade: 1, labelX: 0, labelY: 0,
      labelWidth: widthOf(shownName(this.look, name), `600 ${17 * text}px ${TITLE_FONT}`),
    })).filter((caption) => caption.members.length > 1 && caption.name !== "other");

    const shown = edges.filter((edge) => stars.has(edge.from) && stars.has(edge.to));
    this.edges = shown.map((edge) => (
      { a: stars.get(edge.from), b: stars.get(edge.to), own: edge.type === "relation" ? 0.75 : 0.3, sentAt: -Infinity, sentFrom: null }
    ));
    this.near = new Map(nodes.map((node) => [node.id, new Set()]));
    for (const { from, to } of shown) {
      this.near.get(from).add(to);
      this.near.get(to).add(from);
    }
    const room = (object, count, attributes) => {
      if (object.geometry.attributes.position.count >= count) return;
      object.geometry.dispose();
      object.geometry = geometryOf(count + 50, attributes);
    };
    room(this.dots, nodes.length, POINT_ATTRIBUTES);
    room(this.lines, 2 * this.edges.length, EDGE_ATTRIBUTES);
    room(this.lights, this.edges.length, POINT_ATTRIBUTES);
    this.dots.geometry.setDrawRange(0, nodes.length);
    this.lines.geometry.setDrawRange(0, 2 * this.edges.length);
    this.lights.geometry.setDrawRange(0, 0);
    if (!stars.has(this.hovered)) this.hover(null);
  }

  arrivals(nodes, now) { // when each one appears after the page was opened: from the middle outwards
    const step = Math.min(ARRIVE_STEP_MS, ARRIVE_ALL_MS / Math.max(1, nodes.length));
    this.settledAt = now + nodes.length * step + ARRIVE_MS;
    const ordered = [...nodes].sort((a, b) => Math.hypot(...a.pos) - Math.hypot(...b.pos));
    return new Map(ordered.map((node, order) => [node.id, now + order * step]));
  }

  sendComet(id, now) { // to a new memory: the time when it lands, or null if there is none left
    const isFree = (comet) => comet.id === null || now - comet.start > 2 * COMET_MS; // or no frame ended it: the page was hidden
    const comet = this.comets.find(isFree);
    if (!comet) return null;
    const before = this.comets.filter((other) => !isFree(other)).length;
    const turn = Math.PI * (0.1 + 0.8 * Math.random()); // from above, or from a side
    comet.id = id;
    comet.start = now + before * COMET_STEP_MS;
    this.aim(comet.from, 1.1 * Math.cos(turn), 1.1 * Math.sin(turn), this.view.distance + 5);
    return comet.start + COMET_MS;
  }

  aim(point, x, y, depth) { // sets it to a place in the picture (-1 to 1 both ways), that far in front of the camera
    const half = depth * Math.tan((VIEW_ANGLE * Math.PI) / 360);
    return point.set(x * half * this.camera.aspect, y * half, -depth).applyMatrix4(this.camera.matrixWorld);
  }

  flyTo(id) { // a memory that was searched for, seen from close by
    const star = this.stars.get(id);
    if (star) this.fly({ ...this.goal, x: star.goal[0], y: star.goal[1], z: star.goal[2], distance: CLOSE_UP });
  }

  flyToAll(ids) { // as close as shows all of these
    const goals = ids.filter((id) => this.stars.has(id)).map((id) => this.stars.get(id).goal);
    if (goals.length) this.fly({ ...this.goal, ...lobeView(goals) });
  }

  flyHome() { // to all of it, or to the group that is chosen
    const members = this.group === null ? [] : this.starList.filter((star) => star.node.group === this.group);
    const home = this.flat ? HOME_FLAT : HOME;
    const turns = 2 * Math.PI * Math.round((this.goal.theta - home.theta) / (2 * Math.PI)); // not back through all of them
    const angles = this.flat || !members.length ? { theta: home.theta + turns, phi: home.phi } : {}; // in 3D a group is seen from where one is
    this.fly({ ...home, theta: this.goal.theta, phi: this.goal.phi, ...angles, ...(members.length && lobeView(members.map((star) => star.goal))) });
  }

  // ---------------------------------------------------------------- the look, and where the memories are

  setLook(look) { // the sizes and colours of the stars follow with the next setData
    this.look = look;
    this.sky.material.uniforms.uLight.value = dialOf(look, "dust");
    this.labels.style.setProperty("--text-size", dialOf(look, "text"));
  }

  placeOf(node) { // where somebody has put it, or else its own place
    if (!this.flat) return this.places["3d"][node.id] ?? inScene(node);
    const put = this.places["2d"][node.id];
    return put ? [put[0], put[1], 0] : inPlane(node);
  }

  arrange(places, flat) { // the memories glide to their places
    this.places = places;
    const turned = flat !== this.flat;
    this.flat = flat;
    for (const star of this.starList) if (!this.pulled?.has(star.id)) star.goal = this.placeOf(star.node);
    if (!turned) return;
    if (this.arrived) this.flyHome();
    else Object.assign(this.view, Object.assign(this.goal, flat ? HOME_FLAT : HOME));
    this.touched = false; // in 3D it turns by itself again, until somebody takes hold of it
  }

  tour(labels) { // for a recap: all of it, slowly turning, with only the names of the groups or none. null ends it
    this.touring = labels;
    this.flyHome();
  }

  namesOnMap() { return this.taken.filter((item) => item.className === "caption"); }

  fly(to) {
    this.flight = { from: { ...this.view }, to, start: performance.now() };
    this.touched = true;
  }

  setMatches(ids) { this.found = ids; }

  setGroup(name) { // null = all of them
    if (name === this.group) return;
    this.group = name;
    this.flyHome();
  }

  setCutoff(ms) { this.cutoff = ms; }

  setGlow(on) { this.glow = on ? 1 : 0; }

  setSelected(id) { this.selected = id; }

  setStage(left, right, bottom) {
    this.stage = { left, right, bottom };
    this.fit();
  }

  setLabels(on) { this.showLabels = on; }

  setShown(on) { // nothing is drawn while another tab covers the map
    if (!on) this.hover(null);
    this.renderer.setAnimationLoop(on ? (now) => this.frame(now) : null);
  }

  zoom(factor) { this.goal.distance = clamp(this.goal.distance * factor, DISTANCE.min, DISTANCE.max); }

  step(factor) { // a button or a key, not the wheel
    this.take();
    this.zoom(factor);
  }

  turn(dx, dy) { // in pixels, as with the mouse. A flat map moves instead
    this.take();
    if (this.flat) {
      this.slide(dx, dy);
      return;
    }
    this.goal.theta -= dx * TURN;
    this.goal.phi = clamp(this.goal.phi - dy * TURN, 0.15, Math.PI - 0.15);
  }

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

  // ---------------------------------------------------------------- size and pointer

  resize() {
    this.width = Math.max(1, window.innerWidth);
    this.height = Math.max(1, window.innerHeight);
    const ratio = Math.min(window.devicePixelRatio || 1, 2);
    this.renderer.setPixelRatio(ratio);
    this.renderer.setSize(this.width, this.height, false);
    this.camera.aspect = this.width / this.height;
    this.uniforms.uRatio.value = ratio;
    this.streaks.material.uniforms.uView.value.set(this.width, this.height);
    this.fit();
  }

  fit() { // as large as there is room for, with some left for the labels
    const half = DISTANCE.start * Math.tan((VIEW_ANGLE * Math.PI) / 360); // of the window's height, in the scene
    const wide = half * ((this.width - this.stage.left - this.stage.right) / this.height);
    const high = half * (1 - this.stage.bottom / this.height);
    this.scale = Math.max(0.2, Math.min((high * 0.92) / SHAPE[1], wide * 0.72));
  }

  take() { // whoever takes hold of the camera ends its flight where it is
    if (this.flight) Object.assign(this.goal, this.view);
    this.flight = null;
    this.touched = true;
  }

  perPixel(depth) { return (2 * depth * Math.tan((VIEW_ANGLE * Math.PI) / 360)) / this.height / this.world.scale.x; }

  slide(dx, dy) { // moves the picture under the pointer
    const scale = this.perPixel(this.view.distance);
    const { goal, right, up } = this;
    const at = this.scratch.set(goal.x, goal.y, goal.z).addScaledVector(right, -dx * scale).addScaledVector(up, dy * scale);
    at.clampLength(0, REACH);
    goal.x = at.x;
    goal.y = at.y;
    goal.z = at.z;
  }

  pull(star, dx, dy) { // a memory follows the pointer, at the depth it is at
    const scale = this.perPixel(Math.max(star.depth, 0.1));
    const { right, up } = this;
    const mode = this.flat ? "2d" : "3d";
    for (const id of this.pulled) {
      const other = this.stars.get(id);
      if (!other) continue; // forgotten meanwhile
      other.goal = ["x", "y", "z"].map((axis, i) => clamp(other.goal[i] + (right[axis] * dx - up[axis] * dy) * scale, -REACH, REACH));
      if (this.flat) other.goal[2] = 0; // it may still be turning to the front
      this.places[mode][id] = rounded(this.flat ? other.goal.slice(0, 2) : other.goal);
    }
  }

  drop(isMoved) { // what was pulled stays there
    const mode = this.flat ? "2d" : "3d";
    if (isMoved && this.pulled) this.onArrange(mode, Object.fromEntries([...this.pulled].map((id) => [id, this.places[mode][id]]).filter(([, at]) => at)));
    this.held = this.pulled = null;
  }

  listen() {
    const canvas = this.canvas;
    let travelled = 0;
    let sliding = false;
    let gap = 0; // between two fingers
    let middle = null;
    const place = (event) => ({ x: event.clientX, y: event.clientY });
    const between = () => {
      const [a, b] = [...this.pointers.values()];
      return { wide: Math.hypot(a.x - b.x, a.y - b.y), at: { x: (a.x + b.x) / 2, y: (a.y + b.y) / 2 } };
    };
    canvas.addEventListener("contextmenu", (event) => event.preventDefault()); // the right button moves the picture
    canvas.addEventListener("pointerdown", (event) => {
      this.take();
      if (this.pointers.size === 0) {
        travelled = 0;
        sliding = event.button !== 0 || event.shiftKey;
        const id = sliding ? null : this.pick(place(event), event.pointerType === "touch" ? 22 : HOVER_PX);
        this.held = id === null ? null : this.stars.get(id);
        const together = event.altKey ? this.starList.filter((star) => star.node.group === this.held?.node.group) : [this.held];
        this.pulled = this.held && new Set(together.map((star) => star.id));
      } else this.drop(travelled > CLICK_PX); // a second finger: neither a click nor a pull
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
      const [dx, dy] = [now.x - before.x, now.y - before.y];
      travelled += Math.hypot(dx, dy);
      if (this.pointers.size === 2) {
        const { wide, at } = between();
        if (gap) {
          this.zoom(gap / Math.max(wide, 1));
          this.slide(at.x - middle.x, at.y - middle.y);
        }
        gap = wide;
        middle = at;
      } else if (travelled > CLICK_PX) {
        canvas.classList.add("dragging");
        if (this.held) this.pull(this.held, dx, dy);
        else if (sliding || this.flat) this.slide(dx, dy);
        else this.turn(dx, dy);
      }
    });
    const release = (event, clicked) => {
      if (!this.pointers.delete(event.pointerId)) return;
      gap = 0;
      if (this.pointers.size) return;
      canvas.classList.remove("dragging");
      this.drop(travelled > CLICK_PX);
      if (clicked && !sliding && travelled <= CLICK_PX) this.onSelect(this.pick(place(event), 22));
    };
    canvas.addEventListener("pointerup", (event) => release(event, true));
    canvas.addEventListener("pointercancel", (event) => release(event, false));
    canvas.addEventListener("pointerleave", () => { this.cursor = null; });
    canvas.addEventListener("wheel", (event) => {
      event.preventDefault();
      this.take();
      const pixels = event.deltaMode === 1 ? event.deltaY * 33 : event.deltaY;
      this.zoom(Math.exp(clamp(pixels, -240, 240) * 0.0011));
    }, { passive: false });
  }

  isShown(star) { // not dimmed by the search, the chosen group or the timeline
    return (this.found === null || this.found.has(star.id)) && star.time <= this.cutoff
      && (this.group === null || star.node.group === this.group);
  }

  pick(place, within) { // the memory closest to a place on the screen
    let best = null;
    let least = Infinity;
    for (let i = 0; i < this.starList.length; i += 1) {
      const star = this.starList[i];
      if (star.depth <= 0 || !this.isShown(star)) continue;
      const away = Math.hypot(star.x - place.x, star.y - place.y);
      if (away < least && away <= Math.max(within, star.pixels / 2 + 4)) {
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
    this.isStill = this.still.matches;
    this.moveCamera(now);
    this.sky.material.uniforms.uTime.value = this.isStill ? 0 : now / 1000;
    this.sky.position.copy(this.camera.position).multiplyScalar(0.8); // it follows, so that it stays far away
    this.uniforms.uGlow.value += (this.glow * dialOf(this.look, "glow") - this.uniforms.uGlow.value) * this.ease(6);
    this.placeStars(now);
    this.drawStars();
    this.drawEdges();
    this.drawLights(now);
    this.drawStreaks(now);
    this.hover(this.held ? this.held.id : this.cursor && !this.pointers.size ? this.pick(this.cursor, HOVER_PX) : null);
    this.drawLabels();
    this.renderer.render(this.scene, this.camera);
    this.afterFrame?.();
  }

  moveCamera(now) {
    const { view, goal, shift, stage } = this;
    const speed = this.touring ? TOUR_SPEED : ORBIT_SPEED * dialOf(this.look, "spin");
    const turning = !this.isStill && !this.flat && (this.touring || !this.touched);
    this.spin += ((turning ? speed : 0) - this.spin) * this.ease(turning ? 1.5 : 8);
    if (turning) goal.theta += this.spin * this.passed;
    if (this.flight) {
      const { from, to, start } = this.flight;
      const flown = this.isStill ? 1 : clamp((now - start) / FLIGHT_MS, 0, 1);
      const share = flown * flown * (3 - 2 * flown);
      for (let i = 0; i < FLOWN.length; i += 1) {
        const part = FLOWN[i];
        view[part] = goal[part] = from[part] + (to[part] - from[part]) * share;
      }
      if (flown === 1) this.flight = null;
    }
    for (let i = 0; i < FLOWN.length; i += 1) view[FLOWN[i]] += (goal[FLOWN[i]] - view[FLOWN[i]]) * this.ease(FLOWN_SPEED[i]);
    const settle = this.ease(7);
    shift.x += ((stage.left - stage.right) / 2 - shift.x) * settle;
    shift.y += (-stage.bottom / 2 - shift.y) * settle;
    const scale = this.world.scale.x;
    this.world.scale.setScalar(this.arrived ? scale + (this.scale - scale) * settle : this.scale);
    const target = this.target.set(view.x, view.y, view.z).multiplyScalar(this.world.scale.x);
    this.camera.position.setFromSphericalCoords(view.distance, view.phi, view.theta).add(target);
    this.camera.lookAt(target);
    // Moves the picture and not the target: the scene stays in its place while the camera goes around it.
    this.camera.setViewOffset(this.width, this.height, -shift.x, -shift.y, this.width, this.height);
    this.camera.updateMatrixWorld();
    this.world.updateMatrixWorld();
    this.right.setFromMatrixColumn(this.camera.matrixWorld, 0);
    this.up.setFromMatrixColumn(this.camera.matrixWorld, 1);
    this.uniforms.uDistance.value = view.distance;
    this.uniforms.uZoom.value = DISTANCE.start;
  }

  placeStars(now) { // where each one is, and how much it stands out
    const still = this.isStill;
    const focus = this.hovered ?? this.selected;
    const near = focus === null ? undefined : this.near.get(focus);
    const glide = this.ease(4);
    const dim = this.ease(9);
    const swell = this.ease(14);
    const why = this.why;
    for (let i = 0; i < this.starList.length; i += 1) {
      const star = this.starList[i];
      const { id, at, goal } = star;
      const follow = this.held !== null && this.pulled.has(id) ? 1 : glide;
      for (let axis = 0; axis < 3; axis += 1) at[axis] += (goal[axis] - at[axis]) * follow;

      const seen = this.scratch.set(at[0], at[1], at[2]).applyMatrix4(this.world.matrixWorld)
        .applyMatrix4(this.camera.matrixWorldInverse);
      star.depth = -seen.z;
      seen.applyMatrix4(this.camera.projectionMatrix);
      star.x = (seen.x * 0.5 + 0.5) * this.width;
      star.y = (0.5 - seen.y * 0.5) * this.height;

      why.unmatched = this.found !== null && !this.found.has(id);
      why.others = this.group !== null && star.node.group !== this.group;
      why.later = star.time > this.cutoff;
      const apart = near !== undefined && id !== focus && !near.has(id);
      const shade = shadeOf(why, !apart ? 1 : this.hovered === null ? 0.55 : 0.4);
      star.shade += (shade - star.shade) * dim;
      const grow = id === this.hovered ? 1.25 : id === this.selected ? 1.35 : 1;
      star.grow += (grow - star.grow) * swell;

      const pulsed = (now - star.pulse) / PULSE_MS;
      const age = still ? 1 : clamp((now - star.born) / BIRTH_MS, 0, 1); // 0 until its comet lands
      star.pulsing = pulsed >= 0 && pulsed < 1 && !still ? Math.sin(Math.PI * pulsed) : age < 1 ? Math.sin(Math.PI * age) : 0;
      const come = still ? 1 : clamp((now - star.arrives) / ARRIVE_MS, 0, 1);
      star.present = 1 - (1 - come) ** 3;
      star.pixels = (star.size * star.present * star.grow * (1 + 0.35 * star.pulsing) * DISTANCE.start) / Math.max(star.depth, 0.01);
    }
  }

  drawStars() {
    const { position, aColor, aSize, aAlpha, aGlow, aPulse } = this.dots.geometry.attributes;
    this.starList.sort(this.flat ? byImportance : byDepth);
    for (let i = 0; i < this.starList.length; i += 1) {
      const star = this.starList[i];
      position.setXYZ(i, star.at[0], star.at[1], star.at[2]);
      aColor.setXYZ(i, star.color[0], star.color[1], star.color[2]);
      aSize.setX(i, star.size * star.present * star.grow * (1 + 0.35 * star.pulsing));
      aAlpha.setX(i, star.shade * star.present);
      aGlow.setX(i, star.glow + (star.id === this.selected ? 1 : 0));
      aPulse.setX(i, star.pulsing);
    }
    position.needsUpdate = aColor.needsUpdate = aSize.needsUpdate = aAlpha.needsUpdate = aGlow.needsUpdate = aPulse.needsUpdate = true;
  }

  drawEdges() {
    const { position, aColor, aAlpha } = this.lines.geometry.attributes;
    const focus = this.hovered ?? this.selected;
    const strength = dialOf(this.look, "lines");
    for (let i = 0; i < this.edges.length; i += 1) {
      const { a, b } = this.edges[i];
      const own = Math.min(1, this.edges[i].own * strength);
      const touched = a.id === focus || b.id === focus;
      const alpha = (touched ? Math.max(0.9, own) : own) * Math.min(a.shade, b.shade) * Math.min(a.present, b.present);
      position.setXYZ(2 * i, a.at[0], a.at[1], a.at[2]);
      position.setXYZ(2 * i + 1, b.at[0], b.at[1], b.at[2]);
      aColor.setXYZ(2 * i, a.color[0], a.color[1], a.color[2]); // from the colour of one end to that of the other
      aColor.setXYZ(2 * i + 1, b.color[0], b.color[1], b.color[2]);
      aAlpha.setX(2 * i, alpha);
      aAlpha.setX(2 * i + 1, alpha);
    }
    position.needsUpdate = aColor.needsUpdate = aAlpha.needsUpdate = true;
  }

  drawLights(now) { // all of them are one Points object, which is not drawn at all while there are none
    const running = !this.isStill && now - this.lastLight < LIGHT_MS;
    this.lights.visible = running;
    if (!running) return;
    const { position, aColor, aSize, aAlpha, aGlow, aPulse } = this.lights.geometry.attributes;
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
      aColor.setXYZ(count, 0.92, 0.95, 1);
      aSize.setX(count, 6);
      aAlpha.setX(count, Math.min(1, 4 * Math.sin(Math.PI * gone)) * Math.min(a.shade, b.shade));
      aGlow.setX(count, 1);
      aPulse.setX(count, 1);
      count += 1;
    }
    this.lights.geometry.setDrawRange(0, count);
    position.needsUpdate = aColor.needsUpdate = aSize.needsUpdate = aAlpha.needsUpdate = aGlow.needsUpdate = aPulse.needsUpdate = true;
  }

  shoot(now) { // a shooting star: down and to a side, somewhere in the upper half
    const side = Math.random() < 0.5 ? -1 : 1;
    const x = -side * (0.1 + 0.7 * Math.random());
    const y = 0.45 + 0.5 * Math.random();
    this.shot.start = now;
    this.aim(this.shot.from, x, y, SHOT_DEPTH);
    this.aim(this.shot.to, x + side * (0.55 + 0.3 * Math.random()), y - 0.25 - 0.4 * Math.random(), SHOT_DEPTH);
  }

  drawStreaks(now) { // all of them are one Mesh, which is not drawn at all while there are none
    const { shot, comets, front, rear } = this;
    let count = 0;
    if (this.isStill) {
      shot.start = this.nextShot = -Infinity;
      for (let i = 0; i < comets.length; i += 1) comets[i].id = null;
    } else {
      if (now >= this.nextShot) {
        if (now - this.nextShot < 1000) this.shoot(now); // else it is the first frame, or the page was hidden: not all at once
        this.nextShot = now + SHOT_EVERY_MS[0] + (SHOT_EVERY_MS[1] - SHOT_EVERY_MS[0]) * Math.random();
      }
      const gone = (now - shot.start) / SHOT_MS;
      if (gone >= 0 && gone < 1) {
        front.lerpVectors(shot.from, shot.to, gone);
        rear.lerpVectors(shot.from, shot.to, Math.max(0, gone - SHOT_TAIL));
        this.setStreak(count, SHOT_COLOR, 1.4, 0.85 * Math.min(1, 6 * gone, 3 * (1 - gone)));
        count += 1;
      }
      for (let i = 0; i < comets.length; i += 1) {
        const comet = comets[i];
        if (comet.id === null) continue;
        const star = this.stars.get(comet.id); // by its id: new data brings new stars
        const flown = (now - comet.start) / COMET_MS;
        if (!star || flown >= 1 + COMET_TAIL) comet.id = null;
        if (comet.id === null || flown < 0) continue;
        const way = smooth(Math.min(1, flown));
        const place = this.scratch.set(star.at[0], star.at[1], star.at[2]).multiplyScalar(this.world.scale.x);
        front.lerpVectors(comet.from, place, way);
        rear.lerpVectors(comet.from, place, smooth(clamp(flown - COMET_TAIL, 0, 1))); // after it landed, the tail runs into the dot
        const alpha = flown < 1 ? Math.min(1, 5 * flown) : 1 - (flown - 1) / COMET_TAIL;
        this.setStreak(count, star.color, 1.8 + 1.4 * way, alpha * star.shade);
        count += 1;
      }
    }
    this.streaks.visible = count > 0;
    if (!count) return;
    this.streaks.geometry.setDrawRange(0, 6 * count);
    const { position, aTail, aColor, aSize, aAlpha } = this.streaks.geometry.attributes;
    position.needsUpdate = aTail.needsUpdate = aColor.needsUpdate = aSize.needsUpdate = aAlpha.needsUpdate = true;
  }

  setStreak(slot, color, size, alpha) { // from `rear` to `front`; all four corners get the same, the shader moves them apart
    const { position, aTail, aColor, aSize, aAlpha } = this.streaks.geometry.attributes;
    const { front, rear } = this;
    for (let i = 4 * slot; i < 4 * slot + 4; i += 1) {
      position.setXYZ(i, front.x, front.y, front.z);
      aTail.setXYZ(i, rear.x, rear.y, rear.z);
      aColor.setXYZ(i, color[0], color[1], color[2]);
      aSize.setX(i, size);
      aAlpha.setX(i, alpha);
    }
  }

  tryLabel(item, x, y) { // unless it would cover another one or a dot, or the page would cut it off
    if (x < this.stage.left + 8 || x + item.labelWidth > this.width - this.stage.right - 8) return false;
    item.labelX = x;
    item.labelY = y;
    const size = dialOf(this.look, "text");
    for (let i = 0; i < this.starList.length; i += 1) {
      const star = this.starList[i];
      const radius = star.pixels / 2 + 2;
      if (star !== item && star.shade > 0.2 && star.x + radius > x && star.x - radius < x + item.labelWidth
        && star.y + radius > y + 2 && star.y - radius < y + 16 * size) return false;
    }
    for (let k = 0; k < this.taken.length; k += 1) if (labelsTouch(item, this.taken[k], 19 * size)) return false;
    this.taken.push(item);
    return true;
  }

  drawLabels() { // the names of the groups, then the most important memories, as long as they do not cover each other
    const { ranked, taken } = this;
    ranked.length = taken.length = 0;
    const size = dialOf(this.look, "text");
    if (this.touring ? this.touring === "groups" : this.showLabels) {
      for (let i = 0; i < this.captions.length; i += 1) {
        const caption = this.captions[i];
        let x = 0;
        let top = Infinity;
        let shade = 0;
        for (let k = 0; k < caption.members.length; k += 1) {
          const star = caption.members[k];
          x += star.x / caption.members.length;
          top = Math.min(top, star.y - star.pixels / 2);
          shade = Math.max(shade, star.shade * star.present);
        }
        caption.shade = shade;
        if (this.group === null || this.group === caption.name) this.tryLabel(caption, x - caption.labelWidth / 2, top - 12 - 20 * size);
      }
      for (let i = 0; i < this.starList.length && !this.touring; i += 1) {
        const star = this.starList[i];
        if (star.depth > 0.1 && star.present > 0.5 && this.isShown(star)) ranked.push(star);
      }
      ranked.sort(byWeight);
      for (let i = 0; i < ranked.length && taken.length < MAX_LABELS; i += 1) {
        const star = ranked[i];
        const beside = star.pixels / 2 + 7;
        const y = star.y - 9 * size;
        if (!this.tryLabel(star, star.x + beside, y)) this.tryLabel(star, star.x - beside - star.labelWidth, y);
      }
    }
    while (this.labelPool.length < taken.length) {
      const label = document.createElement("span");
      this.labels.append(label);
      this.labelPool.push(label);
    }
    for (let i = 0; i < this.labelPool.length; i += 1) {
      const label = this.labelPool[i];
      const item = taken[i];
      if (label.hidden !== !item) label.hidden = !item;
      if (!item) continue;
      if (label.textContent !== item.label) label.textContent = item.label;
      if (label.className !== item.className) label.className = item.className;
      label.style.opacity = clamp(item.shade, 0.25, 1).toFixed(2);
      label.style.transform = `translate(${item.labelX.toFixed(1)}px, ${item.labelY.toFixed(1)}px)`;
    }
  }
}
