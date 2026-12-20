// Screenshot vision: the hover-bar button is the only manual trigger. The one automatic
// path is the server's screen check-in, which only exists when the user opts in with
// [idle] screen_checkin = true (ws_client.js answers its request_screenshot).
// selectPrimarySource is pure and shared with main.js (which owns desktopCapturer).
(function (root, factory) {
  const api = factory();
  if (typeof module === "object" && module.exports) module.exports = api;
  else root.OrbScreenshot = api;
})(typeof self !== "undefined" ? self : this, function () {
  "use strict";

  const DEFAULT_PROMPT = "Look at my screen.";
  const CHIP_MS = 1000;

  /**
   * Pick the primary display's source from desktopCapturer.getSources({types: ["screen"]}).
   * Matches display_id to the primary display id; falls back to "screen:0:0", then the first source.
   */
  function selectPrimarySource(sources, primaryDisplayId) {
    if (!Array.isArray(sources) || sources.length === 0) return null;
    const screens = sources.filter((s) => s && String(s.id || "").startsWith("screen:"));
    const pool = screens.length ? screens : sources;
    if (primaryDisplayId != null) {
      const want = String(primaryDisplayId);
      const match = pool.find((s) => String(s.display_id) === want);
      if (match) return match;
    }
    return pool.find((s) => s.id === "screen:0:0") || pool[0];
  }

  /** The prompt to send with the image: typed text if any, else the default. */
  function promptFor(inputText) {
    const t = String(inputText || "").trim();
    return t || DEFAULT_PROMPT;
  }

  // ------------------------------------------------------------- browser

  function boot() {
    const UI = window.OrbUI;
    const bridge = window.orbBridge;
    const button = document.getElementById("btn-shot");
    if (!button || !bridge || !bridge.captureScreen) return;

    let capturing = false;
    button.addEventListener("click", async () => {
      if (capturing || UI.busy) return;
      capturing = true;
      button.disabled = true;
      try {
        const shot = await bridge.captureScreen();
        if (!shot || !shot.ok) {
          UI.showError("Couldn't capture the screen.");
          return;
        }
        UI.showChip("Screenshot attached", CHIP_MS);
        // No text box any more: the prompt is always the default ("Look at my screen.").
        UI.sendMessage({ text: promptFor(""), image_b64: shot.base64, image_mime: shot.mime });
      } finally {
        capturing = false;
        button.disabled = UI.busy;
      }
    });
  }

  if (typeof window !== "undefined" && typeof document !== "undefined") {
    window.addEventListener("DOMContentLoaded", boot);
  }

  return { selectPrimarySource, promptFor, DEFAULT_PROMPT };
});
