// Offscreen capture of the voice-state visuals (manual visual check, not run by `npm test`).
// Renders the real renderer in a hidden window, walks one voice turn (idle / listening, dim ->
// hearing, cyan -> thinking, violet -> speaking, emotion -> listening, dim again) with the pulse
// frozen at its peak and at mid-pulse, and stitches everything into one comparison sheet on a dark and a
// light background. Usage (cwd = orb/): electron e2e/state_capture.js <OUT_DIR>
"use strict";

const { app, BrowserWindow, ipcMain } = require("electron");
const fs = require("node:fs");
const path = require("node:path");

const ORB = path.resolve(__dirname, "..");
const OUT = path.resolve(process.argv[process.argv.length - 1]);

ipcMain.handle("get-config", () => ({ fake: false, dev: false, port: null, token: null }));
ipcMain.handle("is-dev", () => false);
ipcMain.handle("capture-screen", () => ({ ok: false, error: "capture harness" }));
for (const ch of ["set-over", "drag-start", "move", "drag-end", "resize", "reset-size", "popback"]) ipcMain.on(ch, () => {});

// [label, state, pulse level, emotion, amp]
const CASES = [
  ["idle", "idle", 0, "neutral", 0],
  ["listening (= idle)", "listening", 1, "neutral", 0],
  ["hearing (peak)", "hearing", 1, "neutral", 0],
  ["hearing (mid)", "hearing", 0.5, "neutral", 0],
  ["thinking (peak)", "thinking", 1, "neutral", 0],
  ["thinking (mid)", "thinking", 0.5, "neutral", 0],
  ["speaking (happy, amp .6)", "speaking", 0, "happy", 0.6],
  ["speaking (smug, amp .3)", "speaking", 0, "smug", 0.3],
  ["listening (after smug)", "listening", 1, "smug", 0],
];

const wait = (ms) => new Promise((r) => setTimeout(r, ms));

app.whenReady().then(async () => {
  fs.mkdirSync(OUT, { recursive: true });
  const win = new BrowserWindow({
    width: 320, height: 320, show: false, transparent: true, frame: false,
    webPreferences: { preload: path.join(ORB, "preload.js"), contextIsolation: true, sandbox: true, offscreen: true },
  });
  await win.loadFile(path.join(ORB, "renderer", "index.html"));
  await wait(500);
  const shots = [];
  for (const [label, state, level, emotion, amp] of CASES) {
    await win.webContents.executeJavaScript(`(() => {
      const UI = window.OrbUI;
      UI.setEmotion(${JSON.stringify(emotion)});
      UI.setOrbState(${JSON.stringify(state)});
      UI.setPulseOverride(${level});
      UI.snapState();
      UI.setAmp(${amp});
    })()`);
    await wait(450); // emotion transition + a few frames
    let img = await win.webContents.capturePage();
    // retry once if we caught a blink (few bright eye pixels)
    const bright = (im) => {
      const b = im.toBitmap();
      let n = 0;
      for (let p = 0; p < b.length; p += 4) if (b[p] > 235 && b[p + 1] > 235 && b[p + 2] > 235) n++;
      return n;
    };
    if (bright(img) < 200) {
      await wait(250);
      const again = await win.webContents.capturePage();
      if (bright(again) > bright(img)) img = again;
    }
    const file = `state_${state}_${String(level).replace(".", "")}_${emotion}.png`;
    fs.writeFileSync(path.join(OUT, file), img.toPNG());
    shots.push({ label, url: img.toDataURL() });
  }

  // Stitch: one row on a dark desktop, one on a light one.
  const cell = 200;
  const cols = shots.length;
  const sheet = new BrowserWindow({
    width: cols * cell, height: 2 * (cell + 26) + 10, show: false, frame: false,
    webPreferences: { offscreen: true },
  });
  const row = (bg, fg) =>
    `<div style="display:flex;background:${bg}">` +
    shots.map((s) => `<div style="width:${cell}px;text-align:center;color:${fg};font:12px Segoe UI">` +
      `<img src="${s.url}" style="width:${cell}px;height:${cell}px;display:block">${s.label}</div>`).join("") +
    `</div>`;
  const html = `<html><body style="margin:0;background:#111">${row("#2b3038", "#ddd")}` +
    `<div style="height:10px"></div>${row("#d9dde3", "#222")}</body></html>`;
  await sheet.loadURL("data:text/html;charset=utf-8," + encodeURIComponent(html));
  await wait(600);
  const out = await sheet.webContents.capturePage();
  const sheetPath = path.join(OUT, "state_sheet.png");
  fs.writeFileSync(sheetPath, out.toPNG());
  process.stdout.write(JSON.stringify({ sheet: sheetPath, shots: shots.length }) + "\n");
  app.quit();
});
