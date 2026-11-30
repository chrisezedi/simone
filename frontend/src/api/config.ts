import { client } from "./generated/client.gen"

/** Where the API runs locally (`uv run simone`). Used when VITE_SIMONE_API_URL is not set. */
export const DEFAULT_API_URL = "http://127.0.0.1:8000"

export function apiBaseUrl(): string {
  const configured = import.meta.env.VITE_SIMONE_API_URL
  return configured !== undefined && configured !== ""
    ? configured
    : DEFAULT_API_URL
}

/** Points the generated client at the API. Called once on start-up (and by the tests). */
export function configureApi(baseUrl: string): void {
  client.setConfig({ baseUrl })
}
