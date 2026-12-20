// Pure eye math for the orb. No DOM, no Electron: loads as a browser <script>
// (window.Eyes) and as a CommonJS module for `node --test`.
(function (root, factory) {
  const api = factory();
  if (typeof module === "object" && module.exports) module.exports = api;
  else root.Eyes = api;
})(typeof self !== "undefined" ? self : this, function () {
  "use strict";

  const MAX_R = 0.9; // gaze never reaches the rim of the sphere
  const REACH = 4; // cursor this many orb radii away = full sideways look
  const TRAVEL = 0.32; // max eye offset from its rest spot, as a fraction of orb radius
  const EYE_SPACING = 0.36; // eye centres at +/- this fraction of orb radius

  /**
   * Where the eyes look, given the cursor, the orb centre and its radius (same units, e.g. px).
   *
   * Returns:
   *   nx, ny          normalised gaze on the sphere's face, |(nx, ny)| <= 0.9
   *   r               |(nx, ny)|
   *   angle           direction of the gaze in radians (atan2(ny, nx)), 0 when centred
   *   foreshortening  sqrt(1 - r^2): 1 when looking straight out, ~0.44 at the clamp
   *   offsets         {left: {x, y}, right: {x, y}} eye-centre positions relative to the orb centre
   */
  function computeGaze(cursor, center, radius, opts) {
    const o = opts || {};
    const reach = (o.reach || REACH) * radius;
    const nx = reach > 0 ? (cursor.x - center.x) / reach : 0;
    const ny = reach > 0 ? (cursor.y - center.y) / reach : 0;
    return fromNormal(nx, ny, radius, o);
  }

  /**
   * Same result as computeGaze, from an already-normalised gaze (nx, ny).
   * Used by the renderer after smoothing / adding emotion bias. Clamps to maxR.
   */
  function fromNormal(nx, ny, radius, opts) {
    const o = opts || {};
    const maxR = o.maxR == null ? MAX_R : o.maxR;
    const travel = (o.travel == null ? TRAVEL : o.travel) * radius;
    const spacing = (o.spacing == null ? EYE_SPACING : o.spacing) * radius;
    let r = Math.hypot(nx, ny);
    if (r > maxR) {
      nx = (nx / r) * maxR;
      ny = (ny / r) * maxR;
      r = maxR;
    }
    const foreshortening = Math.sqrt(1 - r * r);
    const angle = r > 0 ? Math.atan2(ny, nx) : 0;

    // Points on a sphere move along the surface: horizontal spacing between the
    // eyes shrinks as the face turns sideways (cosine of the yaw).
    const yawSquash = Math.sqrt(1 - nx * nx);
    const ox = nx * travel;
    const oy = ny * travel;
    const half = spacing * yawSquash;
    return {
      nx,
      ny,
      r,
      angle,
      foreshortening,
      offsets: {
        left: { x: ox - half, y: oy },
        right: { x: ox + half, y: oy },
      },
    };
  }

  // Eye geometry used by the renderer (fractions of orb radius).
  const EYE_W = 0.2; // capsule width
  const EYE_H = 0.5; // capsule height
  const EYE_Y = -0.06; // eye row sits slightly above the orb centre
  const LID_PAD = 0.15; // lid cuts are clipped to the eye box padded by this x EYE_W
  const ARC = { cy: 0.22, rad: 1.05, line: 0.62, a0: Math.PI * 1.16, a1: Math.PI * 1.84 }; // happy arc (x eye w/h)

  /** Foreshortening squash applied along the gaze direction. */
  function squashFor(g) {
    return 0.55 + 0.45 * g.foreshortening;
  }

  /**
   * Linear map from eye-local coordinates to canvas offsets from the eye centre, matching the
   * renderer's rotate(angle) scale(squash, 1) rotate(-angle) scale(s). Returns [a, b, c, d]
   * so that (x, y) -> (a*x + c*y, b*x + d*y).
   */
  function eyeMatrix(g, s) {
    const k = squashFor(g);
    const co = Math.cos(g.angle);
    const si = Math.sin(g.angle);
    // R(a) * diag(k, 1) * R(-a)
    const m00 = k * co * co + si * si;
    const m01 = (k - 1) * co * si;
    const m11 = k * si * si + co * co;
    return [m00 * s, m01 * s, m01 * s, m11 * s];
  }

  /** Eye-local box of everything an eye can paint (capsule, plus the happy arc when smile > 0). */
  function inkBox(w, h, smile) {
    const box = { x0: -w / 2, y0: -h / 2, x1: w / 2, y1: h / 2 };
    if (smile > 0) {
      const half = ARC.line * w * 0.5;
      const ax = ARC.rad * w * Math.abs(Math.cos(ARC.a0)) + half;
      box.x0 = Math.min(box.x0, -ax);
      box.x1 = Math.max(box.x1, ax);
      box.y0 = Math.min(box.y0, ARC.cy * h - ARC.rad * w - half, 0);
      box.y1 = Math.max(box.y1, ARC.cy * h + ARC.rad * w * Math.sin(ARC.a0) + half, 0);
    }
    return box;
  }

  /** Eye-local box the lid cuts are clipped to. */
  function lidClipBox(w, h) {
    const pad = w * LID_PAD;
    return { x0: -w / 2 - pad, y0: -h / 2 - pad, x1: w / 2 + pad, y1: h / 2 + pad };
  }

  /** Breathing glow: 0.25 Hz sine, amplitude 0.05. */
  function breath(tMs, hz, amp) {
    const f = hz == null ? 0.25 : hz;
    const a = amp == null ? 0.05 : amp;
    return a * Math.sin(2 * Math.PI * f * (tMs / 1000));
  }

  /** Blink closure 0..1 over `durMs`, eased (fast close, slightly slower open). */
  function blinkAmount(elapsedMs, durMs) {
    if (elapsedMs <= 0 || elapsedMs >= durMs) return 0;
    const t = elapsedMs / durMs;
    const half = 0.45;
    const x = t < half ? t / half : 1 - (t - half) / (1 - half);
    return x * x * (3 - 2 * x); // smoothstep
  }

  /** Linear interpolation helpers used by the renderer. */
  function lerp(a, b, t) {
    return a + (b - a) * t;
  }

  function easeInOut(t) {
    const x = Math.max(0, Math.min(1, t));
    return x < 0.5 ? 2 * x * x : 1 - Math.pow(-2 * x + 2, 2) / 2;
  }

  return {
    computeGaze,
    fromNormal,
    breath,
    blinkAmount,
    lerp,
    easeInOut,
    squashFor,
    eyeMatrix,
    inkBox,
    lidClipBox,
    MAX_R,
    REACH,
    TRAVEL,
    EYE_SPACING,
    EYE_W,
    EYE_H,
    EYE_Y,
    LID_PAD,
    ARC,
  };
});
