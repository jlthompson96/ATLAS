/**
 * Which Pi release this HUD bundle belongs to, for Settings → About: "2 · Dec 4, 2026, 1:45 PM · 286e8a2".
 *
 * deploy.sh builds the HUD on the Mac for every Pi release, after the Pi has reserved the release number, and passes
 * that number, the commit and the build time (UTC) as VITE_ATLAS_RELEASE, VITE_ATLAS_COMMIT and VITE_ATLAS_BUILT (the
 * only VITE_* variables it lets through). The time is shown in the browser's own time zone and date format. Every other
 * build (npm run dev, the mock, CI) has no release number and reads as a development build. The label describes the
 * bundle this browser is running: a tab opened before a deploy keeps showing the older release until it reloads.
 */

/** Same shape as atlas-release's numeric versions. */
const RELEASE_RE = /^[1-9][0-9]{0,14}$/;
const COMMIT_RE = /^[0-9a-f]{7,40}$/;
/** What deploy.sh writes: `date -u +%Y-%m-%dT%H:%M:%SZ`. */
const BUILT_RE = /^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}Z$/;

export interface ReleaseFormat {
  /** BCP 47 locale; the browser's when omitted. */
  locale?: string;
  /** IANA time zone; the browser's when omitted. */
  timeZone?: string;
}

/** The build time as a medium date and short time ("Dec 4, 2026, 1:45 PM"), or null if it isn't a UTC timestamp. */
export function builtLabel(built: string | undefined, format: ReleaseFormat = {}): string | null {
  if (built === undefined || !BUILT_RE.test(built)) return null;
  const when = new Date(built);
  if (Number.isNaN(when.getTime())) return null;
  return new Intl.DateTimeFormat(format.locale, { dateStyle: 'medium', timeStyle: 'short', timeZone: format.timeZone }).format(when);
}

/** Anything that isn't a release number, a git hash or a UTC timestamp is left out, so a stray build variable can't
 * put text here. */
export function releaseLabel(
  release: string | undefined,
  commit: string | undefined,
  built?: string,
  format: ReleaseFormat = {}
): string {
  const r = release !== undefined && RELEASE_RE.test(release) ? release : null;
  if (r === null) return 'development build';
  const c = commit !== undefined && COMMIT_RE.test(commit) ? commit.slice(0, 7) : null;
  return [r, builtLabel(built, format), c].filter((part) => part !== null).join(' · ');
}

export const RELEASE_LABEL = releaseLabel(
  import.meta.env.VITE_ATLAS_RELEASE,
  import.meta.env.VITE_ATLAS_COMMIT,
  import.meta.env.VITE_ATLAS_BUILT
);
