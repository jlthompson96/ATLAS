import { parseHostProfile, type HostMachine } from '../panels/hostview';

/** Served next to the HUD only by the development server; on the Pi it is absent (404) and the HUD says "Pi". */
export const HOST_PROFILE_PATH = '/host-profile.json';

let pending: Promise<HostMachine> | null = null;

/** Which machine fills `host.status.pi`, asked once per page load. Every failure means the Pi. */
export function hostMachine(fetchFn: typeof fetch | undefined = globalThis.fetch): Promise<HostMachine> {
  pending ??= load(fetchFn);
  return pending;
}

/** Tests only: forget the answer so the next call asks again. */
export function resetHostMachine(): void {
  pending = null;
}

async function load(fetchFn: typeof fetch | undefined): Promise<HostMachine> {
  if (typeof fetchFn !== 'function') return 'pi';
  try {
    const response = await fetchFn(HOST_PROFILE_PATH, { cache: 'no-store', credentials: 'same-origin', redirect: 'error' });
    if (!response.ok) return 'pi';
    const text = await response.text();
    return text.length > 1024 ? 'pi' : parseHostProfile(JSON.parse(text));
  } catch {
    return 'pi';
  }
}
