// Offline stand-in for the backend (`npm run fake` / `electron . --fake`):
// canned replies + preview hotkeys, no network. Without --fake, ws_client.js is the feed.
(async function () {
  "use strict";

  const UI = window.OrbUI;
  const cfg = window.orbBridge ? await window.orbBridge.getConfig() : { fake: true };
  if (!cfg.fake) return;
  console.log("[orb] fake feed active (--fake): no server, canned replies");
  UI.setConnection("open");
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

  UI.setFeed({
    send(msg) {
      const emotion = window.Emotions.NAMES[index % window.Emotions.NAMES.length];
      index += 1;
      const line = LINES[emotion];
      const reply = msg.image_b64 ? "Nice screen. I'd say more if I were real." : line.reply;
      UI.setBusy(true);
      setTimeout(() => {
        UI.setBusy(false);
        window.dispatchEvent(
          new CustomEvent("orb:message", { detail: { type: "reply", reply, emotion, sfx: line.sfx } })
        );
      }, 350);
      return { ok: true };
    },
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
