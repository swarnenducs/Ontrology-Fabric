/// <reference types="vitest/config" />
import { defineConfig } from "vite";
import react from "@vitejs/plugin-react";

// The dev server forwards API calls, so the browser sees one origin and the API needs no CORS setting.
// NL2SQL_API_URL points at another API (default: the local REST API on port 8000).
const api = process.env.NL2SQL_API_URL ?? "http://127.0.0.1:8000";
const proxy = Object.fromEntries(["/api", "/admin", "/v1", "/auth", "/health", "/ready"].map((p) => [p, { target: api, changeOrigin: true }]));

export default defineConfig({
  plugins: [react()],
  server: { host: "127.0.0.1", port: 5173, strictPort: true, proxy },
  preview: { host: "127.0.0.1", port: 4173, proxy },
  test: { environment: "jsdom", globals: false },
});
