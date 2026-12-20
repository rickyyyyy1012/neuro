// Plain-node tests for the pure eye math (no Electron): `npm test` / `node --test test/`.
const test = require("node:test");
const assert = require("node:assert/strict");

const Eyes = require("../renderer/eyes.js");
const Emotions = require("../renderer/emotions.js");

const C = { x: 160, y: 160 };
const R = 60;
const close = (a, b, eps = 1e-9) => assert.ok(Math.abs(a - b) <= eps, `${a} != ${b}`);

test("cursor at centre: eyes look straight out", () => {
  const g = Eyes.computeGaze(C, C, R);
  assert.equal(g.nx, 0);
  assert.equal(g.ny, 0);
  assert.equal(g.r, 0);
  assert.equal(g.foreshortening, 1);
  // eyes at rest, symmetric about the centre
  close(g.offsets.left.x, -Eyes.EYE_SPACING * R);
  close(g.offsets.right.x, Eyes.EYE_SPACING * R);
  assert.equal(g.offsets.left.y, 0);
});

test("small offset is linear and unclamped", () => {
  const g = Eyes.computeGaze({ x: C.x + R, y: C.y }, C, R); // 1 radius right -> 1/REACH
  close(g.nx, 1 / Eyes.REACH);
  assert.equal(g.ny, 0);
  close(g.foreshortening, Math.sqrt(1 - g.r * g.r));
});

test("cursor at the edge of reach is clamped to 0.9", () => {
  const g = Eyes.computeGaze({ x: C.x + R * Eyes.REACH, y: C.y }, C, R);
  close(g.nx, 0.9);
  close(g.r, 0.9);
  close(g.foreshortening, Math.sqrt(1 - 0.81));
});

test("far corner clamps radius to 0.9 along the diagonal", () => {
  const g = Eyes.computeGaze({ x: C.x + 5000, y: C.y + 5000 }, C, R);
  close(g.r, 0.9, 1e-12);
  close(g.nx, g.ny);
  close(g.angle, Math.PI / 4);
  close(g.nx, 0.9 / Math.SQRT2);
  assert.ok(g.foreshortening > 0.43 && g.foreshortening < 0.44);
});

test("radius never exceeds 0.9 for any direction", () => {
  for (let a = 0; a < 2 * Math.PI; a += 0.1) {
    const g = Eyes.computeGaze({ x: C.x + Math.cos(a) * 1e6, y: C.y + Math.sin(a) * 1e6 }, C, R);
    assert.ok(g.r <= 0.9 + 1e-12);
    assert.ok(g.foreshortening >= Math.sqrt(1 - 0.81) - 1e-12);
  }
});

test("horizontal mirror symmetry", () => {
  const a = Eyes.computeGaze({ x: C.x + 90, y: C.y - 40 }, C, R);
  const b = Eyes.computeGaze({ x: C.x - 90, y: C.y - 40 }, C, R);
  close(a.nx, -b.nx);
  close(a.ny, b.ny);
  close(a.foreshortening, b.foreshortening);
  close(a.offsets.left.x, -b.offsets.right.x);
  close(a.offsets.right.x, -b.offsets.left.x);
  close(a.offsets.left.y, b.offsets.right.y);
});

test("vertical mirror symmetry", () => {
  const a = Eyes.computeGaze({ x: C.x + 30, y: C.y + 70 }, C, R);
  const b = Eyes.computeGaze({ x: C.x + 30, y: C.y - 70 }, C, R);
  close(a.ny, -b.ny);
  close(a.offsets.left.y, -b.offsets.left.y);
  close(a.offsets.left.x, b.offsets.left.x);
});

test("eye spacing narrows when looking sideways", () => {
  const front = Eyes.computeGaze(C, C, R);
  const side = Eyes.computeGaze({ x: C.x + 1e6, y: C.y }, C, R);
  const w = (g) => g.offsets.right.x - g.offsets.left.x;
  assert.ok(w(side) < w(front));
  close(w(side), w(front) * Math.sqrt(1 - 0.81));
});

test("scales with orb radius", () => {
  const a = Eyes.computeGaze({ x: 100, y: 0 }, { x: 0, y: 0 }, 50);
  const b = Eyes.computeGaze({ x: 200, y: 0 }, { x: 0, y: 0 }, 100);
  close(a.nx, b.nx);
  close(a.offsets.right.x * 2, b.offsets.right.x);
});

test("breath is 0.25 Hz with amplitude 0.05", () => {
  close(Eyes.breath(0), 0);
  close(Eyes.breath(1000), 0.05); // quarter period of a 4 s cycle
  close(Eyes.breath(3000), -0.05);
  close(Eyes.breath(4000), 0, 1e-12);
});

test("blink closes then reopens within its duration", () => {
  assert.equal(Eyes.blinkAmount(0, 120), 0);
  assert.equal(Eyes.blinkAmount(120, 120), 0);
  close(Eyes.blinkAmount(0.45 * 120, 120), 1);
  assert.ok(Eyes.blinkAmount(30, 120) > 0 && Eyes.blinkAmount(30, 120) < 1);
});

test("exactly the seven emotions, in order", () => {
  assert.deepEqual(Emotions.NAMES, ["neutral", "happy", "smug", "annoyed", "surprised", "thinking", "sleepy"]);
  assert.deepEqual(Object.keys(Emotions.TABLE), Emotions.NAMES);
  assert.equal(Emotions.get("excited"), Emotions.TABLE.neutral);
});

test("emotion mix interpolates and hits the endpoints", () => {
  const a = Emotions.get("neutral");
  const b = Emotions.get("surprised");
  assert.deepEqual(Emotions.mix(a, b, 0), a);
  close(Emotions.mix(a, b, 1).left.scale, 1.15);
  close(Emotions.mix(a, b, 0.5).left.scale, 1.075);
  close(Emotions.mix(Emotions.get("neutral"), Emotions.get("thinking"), 1).gx, -0.5);
});

// ---------------------------------------------------------------- eye bounds
// Mirrors render() in orb.js: eye centre = canvas centre + (0, EYE_Y*R) + gaze offset, and an
// eye-local point p maps to centre + eyeMatrix(g, scale) * p. Bounding boxes use the corners of
// the eye-local ink box (conservative for the capsule and the happy arc).

const ORB_R = 100;
const CANVAS = 2 * ORB_R; // the eye canvas is the orb's square
const GLOW_PAD = ORB_R * 0.22 * 1.2; // ctx.shadowBlur at full audio amplitude

function apply(m, x, y) {
  return { x: m[0] * x + m[2] * y, y: m[1] * x + m[3] * y };
}

function corners(box) {
  return [[box.x0, box.y0], [box.x1, box.y0], [box.x0, box.y1], [box.x1, box.y1]];
}

/** Gaze at the cap in direction `a`, plus the emotion's gaze bias (renderer adds it before clamping). */
function capGaze(emo, a) {
  return Eyes.fromNormal(Math.cos(a) * Eyes.MAX_R + emo.gx, Math.sin(a) * Eyes.MAX_R + emo.gy, ORB_R);
}

function eachCase(fn) {
  for (const name of Emotions.NAMES) {
    const emo = Emotions.get(name);
    for (let deg = 0; deg < 360; deg += 5) {
      const g = capGaze(emo, (deg * Math.PI) / 180);
      for (const side of ["left", "right"]) fn(name, deg, g, side, emo[side]);
    }
    // and the emotion's resting gaze (cursor on the orb)
    const g0 = Eyes.fromNormal(emo.gx, emo.gy, ORB_R);
    for (const side of ["left", "right"]) fn(name, "rest", g0, side, emo[side]);
  }
}

test("every emotion at every capped gaze: eyes stay inside the orb circle and the canvas", () => {
  const w = Eyes.EYE_W * ORB_R;
  const h = Eyes.EYE_H * ORB_R;
  eachCase((name, deg, g, side, p) => {
    const m = Eyes.eyeMatrix(g, p.scale);
    const c = { x: g.offsets[side].x, y: g.offsets[side].y + Eyes.EYE_Y * ORB_R };
    for (const [lx, ly] of corners(Eyes.inkBox(w, h, p.smile))) {
      const d = apply(m, lx, ly);
      const x = c.x + d.x;
      const y = c.y + d.y;
      const where = `${name} ${side} eye at gaze ${deg}`;
      assert.ok(Math.hypot(x, y) < ORB_R, `${where}: corner (${x.toFixed(1)}, ${y.toFixed(1)}) leaves the orb`);
      // canvas spans [-R, R] around the orb centre; the glow blur must fit too
      assert.ok(Math.abs(x) + GLOW_PAD <= CANVAS / 2, `${where}: glow leaves the canvas in x`);
      assert.ok(Math.abs(y) + GLOW_PAD <= CANVAS / 2, `${where}: glow leaves the canvas in y`);
    }
  });
});

test("every emotion at every capped gaze: one eye's lid-cut clip never reaches the other eye", () => {
  // Regression: both eyes share one layer and the lids are destination-out cuts, so an
  // unclipped (tilted, 6w-wide) cut from one eye erased the other during sideways gaze.
  const w = Eyes.EYE_W * ORB_R;
  const h = Eyes.EYE_H * ORB_R;
  const clip = Eyes.lidClipBox(w, h);
  for (const name of Emotions.NAMES) {
    for (const other of Emotions.NAMES) {
      // mid cross-fade too: lids from one emotion with the happy arc of another
      const emo = Emotions.mix(Emotions.get(name), Emotions.get(other), 0.5);
      for (let deg = 0; deg < 360; deg += 5) {
        const g = capGaze(emo, (deg * Math.PI) / 180);
        for (const [me, them] of [["left", "right"], ["right", "left"]]) {
          const m = Eyes.eyeMatrix(g, emo[me].scale);
          const det = m[0] * m[3] - m[1] * m[2];
          const inv = [m[3] / det, -m[1] / det, -m[2] / det, m[0] / det];
          const dx = g.offsets[them].x - g.offsets[me].x;
          const dy = g.offsets[them].y - g.offsets[me].y;
          // other eye's ink in this eye's local frame
          const s = emo[them].scale / emo[me].scale;
          const ink = Eyes.inkBox(w, h, Math.max(emo[them].smile, 0));
          const xs = [];
          const ys = [];
          for (const [lx, ly] of corners(ink)) {
            const o = apply(inv, dx, dy);
            xs.push(o.x + lx * s);
            ys.push(o.y + ly * s);
          }
          const overlap =
            Math.min(...xs) < clip.x1 && Math.max(...xs) > clip.x0 && Math.min(...ys) < clip.y1 && Math.max(...ys) > clip.y0;
          assert.ok(!overlap, `${name}->${other} gaze ${deg}: ${me} lid clip overlaps the ${them} eye`);
        }
      }
    }
  }
});
