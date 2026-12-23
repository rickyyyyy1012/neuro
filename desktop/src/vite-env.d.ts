/// <reference types="vite/client" />

interface ImportMetaEnv {
  /** Only for `npm run dev` in a plain browser, see `lib/native.ts`. */
  readonly VITE_NEURO_DEV_TOKEN?: string;
}
