// How a server message is presented: bubble text/style, glow pulse, speech.
// Pure (UMD) so the chat-reply path is unit-tested in node; orb.js and audio.js use it.
(function (root, factory) {
  const api = factory();
  if (typeof module === "object" && module.exports) module.exports = api;
  else root.OrbMessages = api;
})(typeof self !== "undefined" ? self : this, function () {
  "use strict";

  /**
   * {type: "reply" | "proactive", reply, source?, id?} ->
   *   {bubble: string | null, kind: "" | "proactive", pulse: bool, speak: bool}
   * Anything else -> null. A chat reply needs no `source`; only proactive turns are styled.
   */
  function present(m) {
    if (!m || (m.type !== "reply" && m.type !== "proactive")) return null;
    const proactive = m.type === "proactive" || m.source === "proactive";
    const text = m.reply == null ? "" : String(m.reply);
    return {
      bubble: text ? text : null,
      kind: proactive ? "proactive" : "",
      pulse: proactive,
      speak: Boolean(m.id) && Boolean(text),
    };
  }

  function isSpoken(m) {
    const p = present(m);
    return Boolean(p && p.speak);
  }

  return { present, isSpoken };
});
