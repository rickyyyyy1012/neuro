// Minimal, explicit bridge between the sandboxed renderer and main.js.
"use strict";

const { contextBridge, ipcRenderer } = require("electron");

contextBridge.exposeInMainWorld("orbBridge", {
  setOver: (over) => ipcRenderer.send("set-over", { over: Boolean(over) }),
  dragStart: () => ipcRenderer.send("drag-start"),
  move: () => ipcRenderer.send("move"),
  dragEnd: (orbRect) => ipcRenderer.send("drag-end", { orbRect }),
  resize: (delta) => ipcRenderer.send("resize", { delta: Number(delta) || 0 }),
  resetSize: () => ipcRenderer.send("reset-size"),
  popback: () => ipcRenderer.send("popback"),
  isDev: () => ipcRenderer.invoke("is-dev"),
  // {port, token, fake, dev}: port/token come from ORB_PORT / ORB_TOKEN set by the launcher.
  getConfig: () => ipcRenderer.invoke("get-config"),
  // {ok, base64, mime: "image/png", width, height} of the primary display, or {ok: false, error}.
  captureScreen: () => ipcRenderer.invoke("capture-screen"),
  onCursor: (fn) => {
    const handler = (_e, p) => fn(p);
    ipcRenderer.on("cursor", handler);
    return () => ipcRenderer.removeListener("cursor", handler);
  },
});
