import { defineConfig } from "@hey-api/openapi-ts"

// Generates the board's API types, fetch client and TanStack Query options from the running
// API's OpenAPI document (ADR 0015). Run `pnpm gen:api` with the API up (`uv run simone`).
// The generated files are committed; never edit them by hand.
export default defineConfig({
  input: process.env.SIMONE_OPENAPI_URL ?? "http://127.0.0.1:8000/openapi.json",
  output: "src/api/generated",
  plugins: [
    "@hey-api/typescript",
    "@hey-api/client-fetch",
    "@tanstack/react-query",
  ],
})
