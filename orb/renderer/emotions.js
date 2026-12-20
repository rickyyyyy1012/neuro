// Emotion -> eye-shape parameters. Pure data + interpolation; loads in the
// browser (window.Emotions) and in node (module.exports).
//
// Per-eye parameters (fractions of the eye's height unless noted):
//   upper  0..1  upper lid coverage from the top (1 = closed)
//   lower  0..1  lower lid coverage from the bottom
//   tilt   rad   upper lid angle; positive = INNER corner lower (annoyed)
//   smile  0..1  morph from capsule to a smiling arc (happy ^ ^)
//   scale  x     overall eye size multiplier
// Shared parameters:
//   gx, gy       gaze bias added to the cursor gaze (normalised, like nx/ny)
//   blinkMs      blink duration (sleepy blinks slowly)
(function (root, factory) {
  const api = factory();
  if (typeof module === "object" && module.exports) module.exports = api;
  else root.Emotions = api;
})(typeof self !== "undefined" ? self : this, function () {
  "use strict";

  const NAMES = ["neutral", "happy", "smug", "annoyed", "surprised", "thinking", "sleepy"];
  const TRANSITION_MS = 180;

  const EYE = { upper: 0, lower: 0, tilt: 0, smile: 0, scale: 1 };

  function eye(over) {
    return Object.assign({}, EYE, over || {});
  }

  const TABLE = {
    // straight capsules
    neutral: { left: eye(), right: eye(), gx: 0, gy: 0, blinkMs: 120 },
    // smiling crescents (^ ^)
    happy: { left: eye({ smile: 1 }), right: eye({ smile: 1 }), gx: 0, gy: 0, blinkMs: 120 },
    // one eye narrowed, lower lids raised
    smug: {
      left: eye({ upper: 0.34, lower: 0.16, tilt: -0.1 }),
      right: eye({ lower: 0.28 }),
      gx: 0.08,
      gy: 0,
      blinkMs: 140,
    },
    // inner corners angled down
    annoyed: { left: eye({ upper: 0.34, tilt: 0.42 }), right: eye({ upper: 0.34, tilt: 0.42 }), gx: 0, gy: 0, blinkMs: 110 },
    // wider
    surprised: { left: eye({ scale: 1.15 }), right: eye({ scale: 1.15 }), gx: 0, gy: 0, blinkMs: 100 },
    // pupils up-left + slight squint
    thinking: {
      left: eye({ upper: 0.16, lower: 0.14 }),
      right: eye({ upper: 0.16, lower: 0.14 }),
      gx: -0.5,
      gy: -0.55,
      blinkMs: 140,
    },
    // half-closed, slow blink
    sleepy: { left: eye({ upper: 0.5, tilt: -0.08 }), right: eye({ upper: 0.5, tilt: -0.08 }), gx: 0, gy: 0.1, blinkMs: 380 },
  };

  // Outer glow colour per emotion (CSS --glow-color). Eye glow stays white-blue.
  const GLOW_COLORS = {
    neutral: "rgba(170, 220, 255, 0.85)",
    happy: "rgba(255, 214, 140, 0.85)",
    smug: "rgba(205, 170, 255, 0.85)",
    annoyed: "rgba(255, 130, 110, 0.85)",
    surprised: "rgba(140, 245, 255, 0.9)",
    thinking: "rgba(150, 170, 255, 0.85)",
    sleepy: "rgba(150, 150, 205, 0.7)",
  };

  function glowColor(name) {
    return GLOW_COLORS[isEmotion(name) ? name : "neutral"];
  }

  function isEmotion(name) {
    return Object.prototype.hasOwnProperty.call(TABLE, name);
  }

  function get(name) {
    return TABLE[isEmotion(name) ? name : "neutral"];
  }

  function mixEye(a, b, t) {
    const out = {};
    for (const k of Object.keys(EYE)) out[k] = a[k] + (b[k] - a[k]) * t;
    return out;
  }

  /** Interpolate two emotion parameter sets (t in 0..1). */
  function mix(a, b, t) {
    return {
      left: mixEye(a.left, b.left, t),
      right: mixEye(a.right, b.right, t),
      gx: a.gx + (b.gx - a.gx) * t,
      gy: a.gy + (b.gy - a.gy) * t,
      blinkMs: a.blinkMs + (b.blinkMs - a.blinkMs) * t,
    };
  }

  return { NAMES, TABLE, GLOW_COLORS, TRANSITION_MS, isEmotion, get, mix, glowColor };
});
