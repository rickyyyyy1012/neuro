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

  return { computeGaze, fromNormal, breath, blinkAmount, lerp, easeInOut, MAX_R, REACH, TRAVEL, EYE_SPACING };
});
