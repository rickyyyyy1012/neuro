// Offscreen capture of the orb's eyes per emotion and gaze (manual visual check, not run by `npm test`).
// Renders the real renderer in a hidden window, sets an emotion, steers the gaze with the
// cursor feed and writes one PNG per case (cropped to the orb) into OUT_DIR.
// Usage (cwd = orb/): electron e2e/eye_capture.js <OUT_DIR>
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

const CASES = [];
for (const g of [[0, 0], [-0.9, 0], [0.9, 0], [0.9, 0.9], [-0.9, 0.9]]) CASES.push(["annoyed", g]);
for (const e of ["happy", "smug", "surprised", "thinking", "sleepy", "neutral"]) {
  for (const g of [[0, 0], [-0.9, 0], [0.9, 0]]) CASES.push([e, g]);
}

const wait = (ms) => new Promise((r) => setTimeout(r, ms));

app.whenReady().then(async () => {
  fs.mkdirSync(OUT, { recursive: true });
  const win = new BrowserWindow({
    width: 320, height: 320, show: false, transparent: true, frame: false,
    webPreferences: { preload: path.join(ORB, "preload.js"), contextIsolation: true, sandbox: true, offscreen: true },
  });
  await win.loadFile(path.join(ORB, "renderer", "index.html"));
  await wait(400);
  const orb = await win.webContents.executeJavaScript(
    `(() => { const r = document.getElementById("orb").getBoundingClientRect(); return {x: r.left, y: r.top, w: r.width}; })()`,
  );
  const c = { x: orb.x + orb.w / 2, y: orb.y + orb.w / 2 };
  const reach = 4 * (orb.w / 2);
  const results = [];
  for (const [emo, [gx, gy]] of CASES) {
    await win.webContents.executeJavaScript(`window.OrbUI.setEmotion(${JSON.stringify(emo)})`);
    // Keep the cursor "moving" (sub-pixel jitter) so idle drift never kicks in.
    for (let i = 0; i < 8; i++) {
      win.webContents.send("cursor", { x: c.x + gx * reach + (i % 2) * 0.01, y: c.y + gy * reach, t: Date.now() });
      await wait(120);
    }
    // Retry if we caught a blink: pick the frame with the most bright eye pixels of 3.
    let best = null;
    for (let k = 0; k < 3; k++) {
      win.webContents.send("cursor", { x: c.x + gx * reach + (k % 2) * 0.01, y: c.y + gy * reach, t: Date.now() });
      await wait(60);
      const img = await win.webContents.capturePage({ x: Math.floor(orb.x), y: Math.floor(orb.y), width: Math.ceil(orb.w), height: Math.ceil(orb.w) });
      const bmp = img.toBitmap();
      let bright = 0;
      for (let p = 0; p < bmp.length; p += 4) if (bmp[p] > 200 && bmp[p + 1] > 200 && bmp[p + 2] > 200) bright++;
      if (!best || bright > best.bright) best = { img, bright };
    }
    const name = `${emo}_${gx}_${gy}.png`;
    fs.writeFileSync(path.join(OUT, name), best.img.toPNG());
    results.push({ name, bright: best.bright });
  }
  process.stdout.write(JSON.stringify(results) + "\n");
  app.quit();
});
