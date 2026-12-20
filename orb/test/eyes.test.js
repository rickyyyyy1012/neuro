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
