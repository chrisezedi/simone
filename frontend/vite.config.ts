import { resolve } from "node:path"
import tailwindcss from "@tailwindcss/vite"
import react from "@vitejs/plugin-react"
import { defineConfig } from "vite"

// `pnpm dev:mock` runs Vite in "mock" mode: the fake API (MSW) starts in the browser, and its
// worker script is served from `public-mock/`, so no other mode ever ships it.
export default defineConfig(({ mode }) => ({
  plugins: [react(), tailwindcss()],
  publicDir: mode === "mock" ? "public-mock" : false,
  resolve: {
    alias: {
      "@": resolve(import.meta.dirname, "./src"),
    },
  },
  // Fixed port: the API's CORS allows exactly this origin (ADR 0014).
  server: { port: 5173, strictPort: true },
  preview: { port: 5173, strictPort: true },
}))
