// Phase 2 stand-in for the backend: canned replies + preview hotkeys. No network.
// Phase 3 replaces this file with a WebSocket client that emits the same "orb:message" events.
(function () {
  "use strict";

  const UI = window.OrbUI;
  const LINES = {
    neutral: { reply: "Noted. Carry on, I'm watching.", sfx: "none" },
    happy: { reply: "Oh, I like that. You're on a roll today.", sfx: "pop" },
    smug: { reply: "Called it. I always call it.", sfx: "none" },
    annoyed: { reply: "[sigh] You said you'd take a break an hour ago.", sfx: "none" },
    surprised: { reply: "[gasp] Wait, you actually finished it?", sfx: "vine_boom" },
    thinking: { reply: "Hmm. Give me a second with that one.", sfx: "blip" },
    sleepy: { reply: "Mm... still here. Mostly.", sfx: "none" },
  };

  let index = 0;

  window.addEventListener("orb:send", () => {
    const emotion = window.Emotions.NAMES[index % window.Emotions.NAMES.length];
    index += 1;
    const line = LINES[emotion];
    setTimeout(() => {
      window.dispatchEvent(
        new CustomEvent("orb:message", { detail: { type: "reply", reply: line.reply, emotion, sfx: line.sfx } })
      );
    }, 350);
  });

  // ------------------------------------------------------------ hotkeys

  let sleepTimer = null;
  function toggleSleepPreview() {
    clearTimeout(sleepTimer);
    if (UI.sleep === "awake") {
      UI.setSleep("sleepy");
      sleepTimer = setTimeout(() => UI.setSleep("asleep"), 2500);
    } else {
      UI.setSleep("awake");
    }
  }

  window.addEventListener("keydown", (e) => {
    if (UI.isTyping() || e.ctrlKey || e.altKey || e.metaKey || e.repeat) return;
    const k = e.key.toLowerCase();
    if (k === "s") toggleSleepPreview();
    else if (k === "a") UI.previewAmp();
    else if (k === "d") UI.toggleDev();
  });
})();
