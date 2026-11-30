/// <reference types="vite/client" />

interface ImportMetaEnv {
  /** The Simone API address, e.g. http://127.0.0.1:8000 (frontend/.env). */
  readonly VITE_SIMONE_API_URL?: string
}

interface ImportMeta {
  readonly env: ImportMetaEnv
}
