// Voice-state visuals (STT): palette, pulse shape and per-frame values. Pure (UMD) so the
// numbers are unit-tested in node; orb.js applies them as CSS variables + the eye-glow colour.
//
//   idle       dim neutral off-white, no pulse (the baseline; also the sidecar-down fallback)
//   listening  bright cyan: tinted body, big halo, rim ring, gentle pulse 1.00 -> 1.10 / 1.2 s
//   hearing    hotter cyan: stronger tint/halo/ring, fast pulse 1.00 -> 1.16 / 0.7 s
//   thinking   deep violet: tinted body, big halo, slow strong pulse 1.00 -> 1.08 / 1.6 s
//   speaking   no state visuals: the emotion glow + audio amplitude apply unchanged
(function (root, factory) {
  const api = factory();
  if (typeof module === "object" && module.exports) module.exports = api;
  else root.OrbStates = api;
})(typeof self !== "undefined" ? self : this, function () {
  "use strict";

  const NAMES = ["listening", "hearing", "thinking", "speaking", "idle"];

  // rgb: state colour. tint: body overlay alpha. halo: big halo opacity. ring: rim alpha.
  // eye: how far the eye glow moves toward the state colour (0..1). dim: multiplier on the
  // emotion glow (#glow). pulse: [peak scale, period ms] or null.
  const VISUALS = {
    idle: { rgb: [225, 228, 236], tint: 0, halo: 0, ring: 0, eye: 0, dim: 0.45, pulse: null },
    listening: { rgb: [0, 200, 255], tint: 0.5, halo: 0.82, ring: 0.7, eye: 0.85, dim: 0, pulse: [1.1, 1200] },
    hearing: { rgb: [30, 255, 245], tint: 0.9, halo: 1, ring: 1, eye: 1, dim: 0, pulse: [1.16, 700] },
    thinking: { rgb: [130, 40, 255], tint: 0.62, halo: 0.88, ring: 0, eye: 0.9, dim: 0, pulse: [1.08, 1600] },
    speaking: { rgb: [225, 228, 236], tint: 0, halo: 0, ring: 0, eye: 0, dim: 1, pulse: null },
  };

  const EYE_BASE = [190, 230, 255]; // the eyes' own white-blue glow (orb.js)

  function get(state) {
    return VISUALS[NAMES.includes(state) ? state : "idle"];
  }

  /** 0 at rest .. 1 at the pulse peak, cosine-shaped; 0 for states without a pulse. */
  function pulseLevel(state, tMs) {
    const p = get(state).pulse;
    if (!p) return 0;
    const period = p[1];
    return 0.5 - 0.5 * Math.cos((2 * Math.PI * (((tMs % period) + period) % period)) / period);
  }

  /** Scale at pulse level `level` (0..1). */
  function pulseScale(state, level) {
    const p = get(state).pulse;
    return p ? 1 + (p[0] - 1) * level : 1;
  }

  const lerp = (a, b, t) => a + (b - a) * t;

  /** Mix two visual records (for smooth state changes). */
  function mix(a, b, t) {
    return {
      rgb: a.rgb.map((v, i) => lerp(v, b.rgb[i], t)),
      tint: lerp(a.tint, b.tint, t),
      halo: lerp(a.halo, b.halo, t),
      ring: lerp(a.ring, b.ring, t),
      eye: lerp(a.eye, b.eye, t),
      dim: lerp(a.dim, b.dim, t),
    };
  }

  /**
   * Values for one frame. `v` is the (possibly mid-transition) visual, `level` the pulse level.
   * Returns CSS-ready numbers plus the eye glow rgb.
   */
  function frameValues(v, level, scaleAtLevel) {
    const breathe = 0.78 + 0.22 * level;
    return {
      rgb: v.rgb.map((c) => Math.round(c)),
      tint: v.tint * (0.82 + 0.18 * level),
      halo: v.halo * breathe,
      ring: v.ring * breathe,
      scale: scaleAtLevel,
      dim: v.dim,
      eyeRgb: EYE_BASE.map((c, i) => Math.round(lerp(c, v.rgb[i], v.eye))),
    };
  }

  return { NAMES, VISUALS, EYE_BASE, get, pulseLevel, pulseScale, mix, frameValues };
});
