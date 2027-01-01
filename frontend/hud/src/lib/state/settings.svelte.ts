import type { LayoutProfile } from '../generated/events';

export type QualitySetting = 'auto' | 'full' | 'lite' | 'static';
export type MotionSetting = 'system' | 'reduce' | 'full';
export type ProfileSetting = 'auto' | LayoutProfile;
export type TemperatureSetting = 'auto' | 'f' | 'c';
export type TemperatureUnit = 'f' | 'c';
/** TTS voice ids (atlas-voice). Jarvis/bm_* are Kokoro British males (not Marvel/Bettany clones). */
export type TtsVoiceSetting =
  | 'lessac'
  | 'alan'
  | 'jarvis-prime'
  | 'jarvis-classic'
  | 'jarvis-deep'
  | 'bm_lewis'
  | 'bm_george'
  | 'bm_fable';

const KEY = 'atlas.hud.settings.v1';
const QUALITY: readonly QualitySetting[] = ['auto', 'full', 'lite', 'static'];
const MOTION: readonly MotionSetting[] = ['system', 'reduce', 'full'];
const PROFILE: readonly ProfileSetting[] = ['auto', 'kiosk', 'remote', 'compact'];
const TEMPERATURE: readonly TemperatureSetting[] = ['auto', 'f', 'c'];
const TTS_VOICE: readonly TtsVoiceSetting[] = [
  'lessac',
  'alan',
  'jarvis-prime',
  'jarvis-classic',
  'jarvis-deep',
  'bm_lewis',
  'bm_george',
  'bm_fable'
];
/** Regions that read temperatures in Fahrenheit: the US and its territories, and a few others. */
const FAHRENHEIT_REGIONS: ReadonlySet<string> = new Set(['US', 'PR', 'GU', 'VI', 'AS', 'MP', 'UM', 'BS', 'BZ', 'KY', 'PW', 'LR', 'FM', 'MH']);

/** The unit a browser locale such as `en-US` implies; Celsius when the region can't be told. */
/** The reply units (events.v1 1.17.0) that go with a temperature unit: Fahrenheit replies use °F and mph. */
export function replyUnitsFor(unit: TemperatureUnit): 'metric' | 'imperial' {
  return unit === 'f' ? 'imperial' : 'metric';
}

export function localeTemperatureUnit(locale: string): TemperatureUnit {
  try {
    const region = new Intl.Locale(locale).maximize().region;
    return region !== undefined && FAHRENHEIT_REGIONS.has(region) ? 'f' : 'c';
  } catch {
    return 'c';
  }
}

function pick<T extends string>(allowed: readonly T[], v: unknown, fallback: T): T {
  return typeof v === 'string' && (allowed as readonly string[]).includes(v) ? (v as T) : fallback;
}

/**
 * Per-browser display preferences (orb quality, motion, layout, temperature, TTS voice).
 * No secrets, tokens or content ever go into localStorage. Every access is guarded: storage can be
 * blocked or throw (private windows, kiosk profiles) and the HUD must work without it.
 * TTS voice is also applied to atlas-ui via ``/api/tts-voice`` when the user changes it.
 */
export class Settings {
  quality = $state<QualitySetting>('auto');
  motion = $state<MotionSetting>('system');
  profile = $state<ProfileSetting>('auto');
  temperature = $state<TemperatureSetting>('auto');
  ttsVoice = $state<TtsVoiceSetting>('jarvis-deep');
  /** Speak assistant replies even when the user typed (atlas-ui VoiceDesk). */
  speakTextReplies = $state(false);
  /** State sounds: listening, waking the desktop, a slow reply, a failure. Portfolio alerts chime either way. */
  sounds = $state(true);
  /** Live value of the OS-level prefers-reduced-motion media query. */
  systemReducedMotion = $state(false);
  viewportWidth = $state(1280);

  constructor(
    private readonly storage: Pick<Storage, 'getItem' | 'setItem'> | null = safeStorage(),
    /** The browser's language tag; `auto` temperature follows its region. */
    readonly locale: string = browserLocale()
  ) {
    try {
      const raw = this.storage?.getItem(KEY);
      if (raw) {
        const o = JSON.parse(raw) as Record<string, unknown>;
        this.quality = pick(QUALITY, o.quality, 'auto');
        this.motion = pick(MOTION, o.motion, 'system');
        this.profile = pick(PROFILE, o.profile, 'auto');
        this.temperature = pick(TEMPERATURE, o.temperature, 'auto');
        // Prefer jarvis-deep: earlier sessions may still have jarvis-prime saved.
        const saved = pick(TTS_VOICE, o.ttsVoice, 'jarvis-deep');
        this.ttsVoice = saved === 'jarvis-prime' ? 'jarvis-deep' : saved;
        this.speakTextReplies = o.speakTextReplies === true;
        this.sounds = o.sounds !== false;
      }
    } catch {
      /* corrupt or blocked storage: defaults */
    }
  }

  get reducedMotion(): boolean {
    return this.motion === 'reduce' || (this.motion === 'system' && this.systemReducedMotion);
  }

  /** The unit weather temperatures are shown in. The data itself is always Celsius (events.v1). */
  get temperatureUnit(): TemperatureUnit {
    return this.temperature === 'auto' ? localeTemperatureUnit(this.locale) : this.temperature;
  }

  set(
    patch: Partial<{
      quality: QualitySetting;
      motion: MotionSetting;
      profile: ProfileSetting;
      temperature: TemperatureSetting;
      ttsVoice: TtsVoiceSetting;
      speakTextReplies: boolean;
      sounds: boolean;
    }>
  ): void {
    if (patch.quality) this.quality = pick(QUALITY, patch.quality, 'auto');
    if (patch.motion) this.motion = pick(MOTION, patch.motion, 'system');
    if (patch.profile) this.profile = pick(PROFILE, patch.profile, 'auto');
    if (patch.temperature) this.temperature = pick(TEMPERATURE, patch.temperature, 'auto');
    if (patch.ttsVoice) this.ttsVoice = pick(TTS_VOICE, patch.ttsVoice, 'jarvis-deep');
    if (patch.speakTextReplies !== undefined) this.speakTextReplies = patch.speakTextReplies;
    if (patch.sounds !== undefined) this.sounds = patch.sounds;
    try {
      this.storage?.setItem(
        KEY,
        JSON.stringify({
          quality: this.quality,
          motion: this.motion,
          profile: this.profile,
          temperature: this.temperature,
          ttsVoice: this.ttsVoice,
          speakTextReplies: this.speakTextReplies,
          sounds: this.sounds
        })
      );
    } catch {
      /* ignore */
    }
  }
}

/** Apply a TTS voice on the server (paired cookie). Returns false if voice is off or the call failed. */
export async function applyTtsVoice(voice: TtsVoiceSetting): Promise<boolean> {
  try {
    const r = await fetch(`/api/tts-voice?set=${encodeURIComponent(voice)}`, {
      credentials: 'same-origin',
      headers: { Accept: 'application/json' }
    });
    return r.ok;
  } catch {
    return false;
  }
}

/** Tell atlas-ui whether to speak typed chat replies. Returns false if voice is off. */
export async function applySpeakTextReplies(on: boolean): Promise<boolean> {
  try {
    const r = await fetch(`/api/speak-replies?set=${on ? 'on' : 'off'}`, {
      credentials: 'same-origin',
      headers: { Accept: 'application/json' }
    });
    return r.ok;
  } catch {
    return false;
  }
}

function browserLocale(): string {
  try {
    return typeof navigator !== 'undefined' && navigator.language ? navigator.language : '';
  } catch {
    return ''; // no language: Celsius
  }
}

function safeStorage(): Storage | null {
  try {
    return typeof localStorage === 'undefined' ? null : localStorage;
  } catch {
    return null;
  }
}

/** Which layout profile applies: device role first, then viewport width (§4.2). */
export function resolveProfile(setting: ProfileSetting, role: 'kiosk' | 'remote' | undefined, width: number): LayoutProfile {
  if (setting !== 'auto') return setting;
  if (role === 'kiosk') return 'kiosk';
  if (width < 768) return 'compact';
  return 'remote';
}

/** Layout breakpoints (§4.2): wide >= 1280, medium 768..1279, compact < 768. */
export type Breakpoint = 'wide' | 'medium' | 'compact';
export function breakpoint(width: number): Breakpoint {
  return width >= 1280 ? 'wide' : width >= 768 ? 'medium' : 'compact';
}
