/// <reference types="svelte" />
/// <reference types="vite/client" />

/** Set only by deploy/provisioning/deploy.sh for a Pi release (src/lib/release.ts). */
interface ImportMetaEnv {
  readonly VITE_ATLAS_RELEASE?: string;
  readonly VITE_ATLAS_COMMIT?: string;
  readonly VITE_ATLAS_BUILT?: string;
}
