/**
 * Which Pi release this HUD bundle belongs to, for Settings → About.
 *
 * deploy.sh builds the HUD on the Mac for every Pi release, after the Pi has reserved the release number, and passes
 * that number and the commit as VITE_ATLAS_RELEASE and VITE_ATLAS_COMMIT (the only VITE_* variables it lets through).
 * Every other build (npm run dev, the mock, CI) has neither and reads as a development build. The label describes the
 * bundle this browser is running: a tab opened before a deploy keeps showing the older release until it reloads.
 */

/** Same shape as atlas-release's numeric versions. */
const RELEASE_RE = /^[1-9][0-9]{0,14}$/;
const COMMIT_RE = /^[0-9a-f]{7,40}$/;

/** Anything that isn't a release number or a git hash is ignored, so a stray build variable can't put text here. */
export function releaseLabel(release: string | undefined, commit: string | undefined): string {
  const r = release !== undefined && RELEASE_RE.test(release) ? release : null;
  const c = commit !== undefined && COMMIT_RE.test(commit) ? commit.slice(0, 7) : null;
  if (r === null) return 'development build';
  return c === null ? r : `${r} · ${c}`;
}

export const RELEASE_LABEL = releaseLabel(import.meta.env.VITE_ATLAS_RELEASE, import.meta.env.VITE_ATLAS_COMMIT);
