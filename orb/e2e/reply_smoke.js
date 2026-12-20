// End-to-end smoke (run by tests/test_orb_reply_regression.py, not by `npm test`):
// the real renderer in a hidden window, live mode against a running orb server
// (ORB_PORT / ORB_TOKEN). Types a message, then prints one JSON line:
//   {events, bubble, bubbleClass, ttsRequests, errors}
// Usage: electron e2e/reply_smoke.js   (cwd = orb/)
"use strict";

const { app, BrowserWindow, ipcMain } = require("electron");
const path = require("node:path");

const ORB = path.resolve(__dirname, "..");

ipcMain.handle("get-config", () => ({
  fake: false, dev: false, port: Number(process.env.ORB_PORT), token: process.env.ORB_TOKEN,
}));
ipcMain.handle("is-dev", () => false);
ipcMain.handle("capture-screen", () => ({ ok: false, error: "e2e" }));
for (const ch of ["set-over", "drag-start", "move", "drag-end", "resize", "reset-size", "popback"]) ipcMain.on(ch, () => {});

const PROBE = `(async () => {
  const wait = (ms) => new Promise((r) => setTimeout(r, ms));
  const tts = [];
  const realFetch = window.fetch.bind(window);
  window.fetch = async (u, o) => {
    const r = await realFetch(u, o);
    if (String(u).includes("/tts/")) tts.push(r.status);
    return r;
  };
  const events = [];
  addEventListener("orb:message", (e) => events.push({ type: e.detail.type, source: e.detail.source }));
  for (let i = 0; i < 100 && document.getElementById("conn").hidden === false; i++) await wait(50);
  for (let i = 0; i < 100 && !document.getElementById("conn").hidden; i++) await wait(50);
  await wait(300);
  document.getElementById("btn-input").click();
  document.getElementById("say").value = "hello orb";
  document.getElementById("say-form").requestSubmit();
  for (let i = 0; i < 200 && (!events.length || !tts.length); i++) await wait(50);
  const b = document.getElementById("bubble");
  return { events, bubble: b.textContent, bubbleClass: b.className, ttsRequests: tts };
})()`;

app.whenReady().then(async () => {
  const errors = [];
  const win = new BrowserWindow({
    width: 320, height: 320, show: false,
    webPreferences: { preload: path.join(ORB, "preload.js"), contextIsolation: true, sandbox: true },
  });
  win.webContents.on("console-message", (e) => {
    if (e.level === "error") errors.push(e.message);
  });
  let out;
  try {
    await win.loadFile(path.join(ORB, "renderer", "index.html"));
    out = await win.webContents.executeJavaScript(PROBE);
  } catch (err) {
    out = { crash: String((err && err.message) || err) };
  }
  process.stdout.write(JSON.stringify(Object.assign(out, { errors })) + "\n");
  app.quit();
});
