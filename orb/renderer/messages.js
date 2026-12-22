// How a server message is presented: bubble text/style, glow pulse, speech.
// Pure (UMD) so the chat-reply path is unit-tested in node; orb.js and audio.js use it.
(function (root, factory) {
  const api = factory();
  if (typeof module === "object" && module.exports) module.exports = api;
  else root.OrbMessages = api;
})(typeof self !== "undefined" ? self : this, function () {
  "use strict";

  const ORB_STATES = ["listening", "hearing", "thinking", "speaking", "idle"];

  /**
   * {type: "reply" | "proactive", reply, source?, id?, input_source?, display?, speak?, speak_to?} ->
   *   {bubble: string | null, kind: "" | "proactive", pulse: bool, speak: bool}
   * Anything else -> null. A chat reply needs no `source`; only proactive turns are styled.
   * display "terminal" (typed in the terminal): no bubble, the orb only speaks it.
   * A missing display means "both"; a missing speak means true.
   * speak_to (who plays the audio: "orb" and/or "discord") decides over speak when it is there.
   */
  function present(m) {
    if (!m || (m.type !== "reply" && m.type !== "proactive")) return null;
    const proactive = m.type === "proactive" || m.source === "proactive";
    const text = m.reply == null ? "" : String(m.reply);
    const showBubble = m.display !== "terminal";
    const forOrb = Array.isArray(m.speak_to) ? m.speak_to.includes("orb") : m.speak !== false;
    return {
      bubble: text && showBubble ? text : null,
      kind: proactive ? "proactive" : "",
      pulse: proactive,
      speak: Boolean(m.id) && Boolean(text) && forOrb,
    };
  }

  /** Server orb_state -> the value for <html data-orb-state>; unknown -> "idle". */
  function orbState(state) {
    return ORB_STATES.includes(state) ? state : "idle";
  }

  function isSpoken(m) {
    const p = present(m);
    return Boolean(p && p.speak);
  }

  return { present, isSpoken, orbState, ORB_STATES };
});
