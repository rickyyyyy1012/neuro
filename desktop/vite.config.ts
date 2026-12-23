import react from "@vitejs/plugin-react";
import { defineConfig } from "vitest/config";

const host = process.env.TAURI_DEV_HOST;
// `npm run dev` in a plain browser, without Tauri: requests to /__service go to a service on this port.
const servicePort = process.env.NEURO_DEV_PORT;

export default defineConfig({
  plugins: [react()],
  clearScreen: false, // keep Rust's errors on the screen
  server: {
    port: Number(process.env.NEURO_DEV_UI_PORT ?? 1420),
    strictPort: true, // tauri.conf.json names the port
    host: host || "127.0.0.1",
    hmr: host ? { protocol: "ws", host, port: 1421 } : undefined,
    watch: { ignored: ["**/src-tauri/**"] },
    proxy: servicePort
      ? {
          "/__service": {
            target: `http://127.0.0.1:${servicePort}`,
            ws: true,
            rewrite: (path) => path.replace(/^\/__service/, ""),
          },
        }
      : undefined,
  },
  test: { include: ["src/**/*.test.ts"] },
});
