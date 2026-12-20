// Electron main process for the companion orb (Phase 2: visuals only, fake feed).
"use strict";

const { app, BrowserWindow, ipcMain, screen } = require("electron");
const path = require("node:path");

const DEV = process.argv.includes("--dev");
const SIZE = 320;
const MIN_SIZE = 200;
const MAX_SIZE = 600;
const CURSOR_POLL_MS = 16;

let win = null;
let cursorTimer = null;
let lastCursor = { x: NaN, y: NaN };
let drag = null; // { startCursor, startBounds }

function initialBounds() {
  const area = screen.getPrimaryDisplay().workArea;
  return {
    x: Math.round(area.x + area.width - SIZE - 40),
    y: Math.round(area.y + area.height - SIZE - 40),
    width: SIZE,
    height: SIZE,
  };
}

function createWindow() {
  win = new BrowserWindow({
    ...initialBounds(),
    transparent: true,
    frame: false,
    resizable: true,
    alwaysOnTop: true,
    hasShadow: false,
    skipTaskbar: true,
    minWidth: MIN_SIZE,
    minHeight: MIN_SIZE,
    maxWidth: MAX_SIZE,
    maxHeight: MAX_SIZE,
    backgroundColor: "#00000000",
    show: false,
    webPreferences: {
      preload: path.join(__dirname, "preload.js"),
      contextIsolation: true,
      nodeIntegration: false,
      sandbox: true,
      devTools: DEV,
    },
  });

  win.setAlwaysOnTop(true, "screen-saver");
  // Start fully click-through; mouse moves are still forwarded to the renderer
  // so it can hit-test the orb and turn click-through off while hovering it.
  win.setIgnoreMouseEvents(true, { forward: true });

  win.loadFile(path.join(__dirname, "renderer", "index.html"));
  win.once("ready-to-show", () => win.showInactive());
  if (DEV) win.webContents.openDevTools({ mode: "detach" });

  win.on("closed", () => {
    win = null;
    if (cursorTimer) clearInterval(cursorTimer);
  });

  // Global cursor feed: the eyes follow the cursor anywhere on screen, not only over the window.
  cursorTimer = setInterval(sendCursor, CURSOR_POLL_MS);
}

function sendCursor() {
  if (!win || win.isDestroyed()) return;
  const p = screen.getCursorScreenPoint();
  if (drag) moveWithCursor(p);
  if (p.x === lastCursor.x && p.y === lastCursor.y) return;
  lastCursor = p;
  const b = win.getBounds();
  win.webContents.send("cursor", { x: p.x - b.x, y: p.y - b.y, t: Date.now() });
}

// ------------------------------------------------------------------ drag

function moveWithCursor(p) {
  const { startCursor, startBounds } = drag;
  // setBounds (not setPosition) keeps the size fixed on mixed-DPI setups.
  win.setBounds({
    x: Math.round(startBounds.x + (p.x - startCursor.x)),
    y: Math.round(startBounds.y + (p.y - startCursor.y)),
    width: startBounds.width,
    height: startBounds.height,
  });
}

/** Clamp so the orb circle (rect in window coords) stays inside its display's work area. */
function clampOnScreen(orbRect) {
  const b = win.getBounds();
  const r = orbRect || { x: 0, y: 0, width: b.width, height: b.height };
  const centre = { x: Math.round(b.x + r.x + r.width / 2), y: Math.round(b.y + r.y + r.height / 2) };
  const area = screen.getDisplayNearestPoint(centre).workArea;
  const minX = area.x - r.x;
  const maxX = area.x + area.width - (r.x + r.width);
  const minY = area.y - r.y;
  const maxY = area.y + area.height - (r.y + r.height);
  const x = Math.round(Math.min(Math.max(b.x, minX), maxX));
  const y = Math.round(Math.min(Math.max(b.y, minY), maxY));
  if (x !== b.x || y !== b.y) win.setBounds({ x, y, width: b.width, height: b.height });
}

// ------------------------------------------------------------------- IPC

ipcMain.on("set-over", (_e, msg) => {
  if (!win) return;
  const over = Boolean(msg && msg.over);
  win.setIgnoreMouseEvents(!over, { forward: true });
});

ipcMain.on("drag-start", () => {
  if (!win) return;
  drag = { startCursor: screen.getCursorScreenPoint(), startBounds: win.getBounds() };
});

ipcMain.on("move", () => {
  // The renderer reports pointer moves while dragging; the position itself comes
  // from the OS cursor so DPI scaling and fast flicks can't desync it.
  if (win && drag) moveWithCursor(screen.getCursorScreenPoint());
});

ipcMain.on("drag-end", (_e, msg) => {
  if (!win) return;
  if (drag) moveWithCursor(screen.getCursorScreenPoint());
  drag = null;
  clampOnScreen(msg && msg.orbRect);
});

ipcMain.on("resize", (_e, msg) => {
  if (!win) return;
  const b = win.getBounds();
  const size = Math.round(Math.min(MAX_SIZE, Math.max(MIN_SIZE, b.width + Number(msg && msg.delta || 0))));
  if (size === b.width) return;
  const cx = b.x + b.width / 2;
  const cy = b.y + b.height / 2;
  win.setBounds({ x: Math.round(cx - size / 2), y: Math.round(cy - size / 2), width: size, height: size });
});

ipcMain.on("popback", () => app.quit());

ipcMain.handle("is-dev", () => DEV);

// --------------------------------------------------------------- lifecycle

if (!app.requestSingleInstanceLock()) {
  app.quit();
} else {
  app.whenReady().then(createWindow);
  app.on("window-all-closed", () => app.quit());
}
