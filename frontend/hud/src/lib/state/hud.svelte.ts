import { SvelteSet } from 'svelte/reactivity';
import type {
  ActionPending,
  Alert,
  ClientPayloads,
  ClientType,
  Device,
  DeviceEntry,
  DeviceRole,
  GoogleReauthState,
  HealthReauthState,
  HostStatus,
  LayoutProfile,
  LayoutSlots,
  HistoryFound,
  SkillListed,
  SkillEdit,
  LearningTimelineListed,
  JobListed,
  JobEdit,
  HealthListed,
  MemoryListed,
  MemoryReviewListed,
  MemorySettingsSet,
  PairingCode,
  PanelUpdate,
  PortfolioAlertRule,
  PortfolioData,
  PortfolioPreview,
  PrivacyMode,
  ReplyUnits,
  StateChanged,
  SyncSnapshot,
  TaskProgress,
  TaskTrail,
  Transcript,
  TtsAudio
} from '../generated/events';
import { REQUEST_RESULT_MESSAGES, resultMessage } from '../format/codes';
import { safeText } from '../format/text';
import { applyHudPin, withPin, type HudPin } from '../pin';
import { EnvelopeBuffer } from '../orb/envelope';
import { TurnCues, type Cue } from '../voice/cues';
import { Endpointer } from '../voice/endpoint';
import { announceText } from '../orb/spec';
import type { ClockSync } from '../protocol/clock';
import type { ConnectionStatus } from '../protocol/client';
import type { ServerMessage } from '../protocol/messages';

/** The slice of HudClient the store needs, so tests can supply a fake. */
export interface Transport {
  readonly isOpen: boolean;
  readonly clock: ClockSync;
  send<T extends ClientType>(type: T, payload: ClientPayloads[T]): number | null;
  request<T extends ClientType>(
    type: T,
    payload: ClientPayloads[T],
    opts?: { until?: (m: ServerMessage) => boolean; timeoutMs?: number; onSent?: (seq: number) => void }
  ): Promise<ServerMessage | null>;
}

/** Microphone and speaker for tap-to-talk (src/lib/voice); tests supply a fake. */
export interface VoiceIO {
  /** Start capturing; `onChunk` gets 100 ms of 16 kHz s16le as base64 plus its levels. Resolves to an error name or null. */
  startMic(onChunk: (c: { pcm: string; levels: number[] }) => void): Promise<'denied' | 'unsupported' | 'failed' | null>;
  /** Stop capturing; the last partial chunk is delivered synchronously first. */
  stopMic(): void;
  /** Allow audio playback (call from a user gesture). */
  unlock(): void;
  play(p: TtsAudio): void;
  stopPlayback(): void;
  /** The alert earcon (optional: a device without audio just doesn't chime). */
  chime?(): void;
  /** A state sound: listening, waking, done, failed (optional, and off in Settings → Sounds). */
  cue?(name: Cue): void;
}

/** events.v1 PortfolioImport.csv maxLength. */
export const MAX_IMPORT_CHARS = 200_000;
/** atlas-ui closes a WebSocket frame over 256 KiB; keep the JSON-escaped, UTF-8 CSV well under it. */
export const MAX_IMPORT_FRAME_BYTES = 240_000;
/** A positions export is tens of KB: refuse anything bigger before reading it into memory. */
export const MAX_IMPORT_FILE_BYTES = 1_000_000;
/** events.v1 `Symbol` and a non-negative `Decimal`, checked before sending (atlas-market checks again). */
const SYMBOL_RE = /^[A-Z0-9.^-]{1,12}$/;
/** events.v1 GoogleReauthState.consent_url: Google's consent page and nothing else. */
export const CONSENT_URL_RE = /^https:\/\/accounts\.google\.com\/o\/oauth2\/v2\/auth\?/;
/** events.v1 HealthReauthState.consent_url: Withings or Oura consent pages only. */
export const HEALTH_CONSENT_URL_RE =
  /^https:\/\/(account\.withings\.com\/oauth2_user\/authorize2|cloud\.ouraring\.com\/oauth\/authorize)\?/;
/** What the browser lands on after consent: a loopback redirect carrying state and code. */
const REDIRECT_RE = /^http:\/\/127\.0\.0\.1:\d{1,5}\/?\?\S*\bstate=\S*$/;
export type HealthVendor = 'withings' | 'oura';
const RULE_VALUE_RE = /^(0|[1-9][0-9]{0,11})(\.[0-9]{1,8})?$/;

/** events.v1 DeviceName: 1–40 characters. */
export const MAX_DEVICE_NAME = 40;

/** Recordings end on their own just before the server's 30 s limit. */
export const MAX_TALK_MS = 29_000;

const MIC_ERRORS: Record<'denied' | 'unsupported' | 'failed', string> = {
  denied: 'Microphone blocked. Allow it for this site in the browser settings, or type instead.',
  unsupported: "This browser can't record audio here. Type instead.",
  failed: "Couldn't open the microphone. Type instead."
};

export type FullAction = Extract<ActionPending, { redacted: false }>;
export type Layouts = Partial<Record<LayoutProfile, LayoutSlots>>;

export interface Notice {
  id: number;
  level: 'info' | 'warn' | 'error';
  text: string;
}

export interface Outcome {
  ok: boolean;
  code?: string;
  message: string;
}

/** A markdown export that has arrived and not yet been downloaded. Not stored on the class. */
export interface MemoryExportFile {
  filename: string;
  markdown: string;
  count: number;
}

const MAX_ALERTS = 20;
/** events.v1 1.15.0 MemoryEdit.text. */
export const MAX_MEMORY_EDIT = 500;
const MAX_TRANSCRIPT = 50;

export class HudStore {
  /**
   * The units replies should use (events.v1 1.17.0), sent with every text.input and ptt.start. App wires it to
   * Settings → Temperature; until then, metric (the contract's default).
   */
  replyUnits: () => ReplyUnits = () => 'metric';
  connection = $state<ConnectionStatus>('closed');
  /** True once a sync.snapshot has been applied on this connection. */
  synced = $state(false);
  device = $state<Device | null>(null);
  server = $state<SyncSnapshot['server'] | null>(null);

  orb = $state<StateChanged>({ state: 'idle' });
  /** Client clock (ms) when `orb` was received, for interpolating the wake countdown. */
  orbAt = $state(0);
  host = $state<HostStatus | null>(null);
  privacy = $state<PrivacyMode>({ on: false, reason: 'user' });
  panels = $state<Record<string, PanelUpdate>>({});
  actions = $state<ActionPending[]>([]);
  /** Approved but not yet executed/failed. */
  approved = $state<Record<string, true>>({});
  /** Latest terminal outcome per action, so an open dialog can show what happened. */
  resolved = $state<Record<string, { outcome: string; code?: string }>>({});
  tasks = $state<TaskProgress[]>([]);
  alerts = $state<Alert[]>([]);
  dismissedAlerts = $state<Record<string, true>>({});
  transcript = $state<Transcript[]>([]);
  partial = $state<Transcript | null>(null);
  streaming = $state<{ utterance_id: string; text: string } | null>(null);
  layouts = $state<Layouts>({});
  notices = $state<Notice[]>([]);
  /** Text for the ARIA live regions. */
  announcement = $state('');
  urgent = $state('');
  /** Step-up token: kept in memory only, never logged or persisted. `expiresAt` is on the client clock. */
  stepUp = $state<{ token: string; expiresAt: number } | null>(null);
  /** The pending CSV import's preview (events.v1 1.4.0): this device only, gone on reconnect and in privacy mode. */
  importPreview = $state<PortfolioPreview | null>(null);
  /** The Google reconnect flow this device started (events.v1 1.8.0): this device only, gone on reconnect. */
  reauth = $state<GoogleReauthState | null>(null);
  healthReauth = $state<HealthReauthState | null>(null);
  /**
   * The pairing code this device just made (events.v1 1.10.0): shown once, in memory only, never logged or
   * persisted. Gone when it's used, cancelled or privacy mode turns on.
   */
  pairing = $state<PairingCode | null>(null);
  /** The device that used this device's last code ("Paired ✓"). */
  paired = $state<DeviceEntry | null>(null);
  /** Paired devices, from the last `device.list` (null: not asked yet, or privacy mode). */
  devices = $state<DeviceEntry[] | null>(null);
  /** Research trails by task, from `task.trail` (events.v1 1.12.0). Dropped when privacy mode turns on. */
  trails = $state<Record<string, TaskTrail>>({});
  /**
   * The Memory tab (events.v1 1.15.0): rows and settings from the last `memory.list` (null: not asked yet, or
   * privacy mode). Row text is sensitive: rendered as plain text, never logged or persisted.
   */
  memories = $state<MemoryListed | null>(null);
  /**
   * Conversation history (events.v1 1.18.0): turns from the last `history.search`. Dropped in privacy mode.
   * Turn text is sensitive: plain text only, never logged or persisted.
   */
  history = $state<HistoryFound | null>(null);
  /**
   * Skills (events.v1 1.19.0): drafts, active and disabled skills from the last `skill.list`.
   * Dropped in privacy mode. Skill text is sensitive: plain text only, never logged or persisted.
   */
  skills = $state<SkillListed | null>(null);
  /**
   * Skill ids and statuses kept in privacy mode so reject, disable and delete can still run.
   * Descriptions, triggers and steps are dropped with `skills`.
   */
  skillCleanup = $state<{ id: string; status: 'draft' | 'active' | 'stale' | 'disabled' | 'archived' }[] | null>(null);
  /**
   * Learning timeline (events.v1 1.22.0). In privacy mode events keep structure and omit text.
   */
  timeline = $state<LearningTimelineListed | null>(null);
  /**
   * Pending memory proposals (events.v1 1.20.0). Dropped in privacy mode. Text is sensitive.
   */
  pendingMemories = $state<MemoryReviewListed | null>(null);
  /**
   * Pending ids and kinds kept in privacy mode so reject can still run. Text is dropped.
   */
  pendingCleanup = $state<{ id: string; kind: 'add' | 'edit' | 'merge' | 'expire' }[] | null>(null);
  /**
   * Jobs (events.v1 1.21.0): pending, active, paused and done jobs from the last `job.list`.
   * Dropped in privacy mode. Job text is sensitive: plain text only, never logged or persisted.
   */
  jobs = $state<JobListed | null>(null);
  /**
   * Job ids and statuses kept in privacy mode so pause, reject and delete can still run.
   */
  jobCleanup = $state<{ id: string; status: 'pending' | 'active' | 'paused' | 'done' }[] | null>(null);
  /**
   * System health (events.v1 1.24.0). Allowed in privacy mode: no conversation content.
   * The kiosk receives a reduced snapshot.
   */
  health = $state<HealthListed | null>(null);
  /** Resolves the in-flight memory export. The markdown is not kept on the store. */
  private exportWait: ((file: MemoryExportFile | null) => void) | null = null;
  pttActive = $state(false);
  /** True from Talk press until the mic is up or the start is aborted. */
  talkBusy = $state(false);
  /** Frame counters for diagnostics (no content). */
  unknownEnumSeen = $state(0);
  /** Mail or calendar row the next question is about. Cleared in privacy mode. */
  pin = $state<HudPin | null>(null);
  /** In-flight /api/pin so Talk waits for the spoken pin to match About. */
  pinSync: Promise<unknown> | null = null;
  /** Reader sheet target (meta only; never a body). */
  reader = $state<HudPin | null>(null);
  phoneTab = $state<'talk' | 'mail' | 'today' | 'portfolio'>('talk');

  readonly audio = { tts: new EnvelopeBuffer(), mic: new EnvelopeBuffer(60, 160) };

  private silent = new SvelteSet<number>();
  private hiddenTranscript = new SvelteSet<string>();
  private lastOrbAnnouncement = '';
  private noticeSeq = 0;
  private transport: Transport | null = null;
  private voiceIO: VoiceIO | null = null;
  private readonly turnCues = new TurnCues();
  private talk: {
    chunk: number;
    accepted: boolean;
    queued: string[];
    timer: ReturnType<typeof setTimeout> | null;
    endpoint: Endpointer | null; // tap mode: ends the turn when you stop talking
  } | null = null;
  private talkStarting: Promise<void> | null = null;
  /** Escape during start: throw the recording away instead of sending it. */
  private talkCancel = false;
  /** Serializes /api/pin so a later clear cannot be overwritten by an earlier set. */
  private pinOp: Promise<boolean> = Promise.resolve(true);
  private clientNow: () => number;

  constructor(clientNow: () => number = () => performance.timeOrigin + performance.now()) {
    this.clientNow = clientNow;
  }

  attach(transport: Transport): void {
    this.transport = transport;
  }

  attachVoice(io: VoiceIO): void {
    this.voiceIO = io;
  }

  // --- derived -----------------------------------------------------------------------------------------

  get canApprove(): boolean {
    return this.device?.can_approve === true;
  }
  /** The server says whether this device may talk (events.v1 1.3.0); older servers don't, so allow and let it refuse. */
  get canTalk(): boolean {
    return this.device?.can_talk !== false;
  }
  get canUnlock(): boolean {
    return this.device?.can_unlock_portfolio === true;
  }
  /** The research trail is for remote devices (events.v1 1.12.0): the kiosk is a wall display. */
  get canSeeTrail(): boolean {
    return this.device?.role === 'remote';
  }
  /** Market capability (owner 2026-12-02): a remote device. The kiosk is view-only. */
  get canRefreshMarkets(): boolean {
    return this.device?.role === 'remote';
  }
  get pendingCount(): number {
    return this.actions.length;
  }
  get activeAlerts(): Alert[] {
    const unlocked = this.portfolioUnlocked;
    return this.alerts.filter(
      (a) => !this.dismissedAlerts[a.alert_id] && !(unlocked && a.code === 'PORTFOLIO_LOCKED')
    );
  }
  /**
   * The Portfolio panel says unlocked (full or redacted shape). A PORTFOLIO_LOCKED alert from atlas-market
   * (services.md 1.16.0) has no "cleared" event: it is hidden while this holds.
   */
  get portfolioUnlocked(): boolean {
    const data = this.panels.portfolio?.data as { locked?: unknown } | undefined;
    return data?.locked === false;
  }
  /** Pair and manage devices (events.v1 1.10.0): a device that can approve, i.e. remote. */
  get canManageDevices(): boolean {
    return this.canApprove;
  }
  get stepUpValid(): boolean {
    return this.stepUp !== null && this.stepUp.expiresAt > this.clientNow();
  }
  /** Server time now, from the clock-offset estimate. */
  serverNow(): number {
    return this.transport ? this.transport.clock.serverNow(this.clientNow()) : this.clientNow();
  }

  /** Convert a client-clock time (e.g. the 1 Hz ticker) to server time. */
  toServer(clientMs: number): number {
    return this.transport ? clientMs + this.transport.clock.offsetMs : clientMs;
  }

  // --- connection ------------------------------------------------------------------------------------

  setConnection(status: ConnectionStatus): void {
    this.connection = status;
  }

  /** The socket dropped or reopened: forget per-connection state (a snapshot will follow). */
  onConnection(open: boolean): void {
    this.synced = false;
    this.turnCues.reset();
    this.endTalkLocally();
    this.silent.clear();
    this.audio.tts.clear();
    this.audio.mic.clear();
    if (!open) this.announce('Disconnected from ATLAS core');
  }

  // --- inbound -----------------------------------------------------------------------------------------

  apply(msg: ServerMessage): void {
    switch (msg.type) {
      case 'state.changed':
        this.setOrb(msg.payload);
        break;
      case 'audio.level': {
        const p = msg.payload;
        (p.stream === 'tts' ? this.audio.tts : p.stream === 'mic' ? this.audio.mic : null)?.push(p.t_play, p.frame_ms || 16, p.levels);
        break;
      }
      case 'transcript.partial':
        this.partial = msg.payload;
        break;
      case 'transcript.final':
        this.addTranscript(msg.payload);
        break;
      case 'assistant.delta': {
        const p = msg.payload;
        this.streaming =
          this.streaming?.utterance_id === p.utterance_id
            ? { utterance_id: p.utterance_id, text: this.streaming.text + p.text }
            : { utterance_id: p.utterance_id, text: p.text };
        break;
      }
      case 'panel.update':
        this.panels[msg.payload.panel_id] = msg.payload;
        if (msg.payload.panel_id === 'portfolio') this.onPortfolioAlerts(msg.payload, true);
        break;
      case 'host.status':
        this.host = msg.payload;
        break;
      case 'task.progress':
        this.tasks = upsert(this.tasks, msg.payload, (t) => t.task_id).slice(-50);
        break;
      case 'action.pending':
        this.actions = upsert(this.actions, msg.payload, (a) => a.action_id).slice(-50);
        if (!msg.payload.redacted) this.announce(`Approval needed: ${safeText(msg.payload.summary, 120)}`);
        break;
      case 'action.resolved':
        this.onResolved(msg.payload);
        break;
      case 'alert':
        this.alerts = [...this.alerts.filter((a) => a.alert_id !== msg.payload.alert_id), msg.payload].slice(-MAX_ALERTS);
        if (msg.payload.level === 'critical') this.urgent = `${msg.payload.code}: ${safeText(msg.payload.message, 160)}`;
        else this.announce(`${msg.payload.level === 'warn' ? 'Warning' : 'Notice'}: ${safeText(msg.payload.message, 160)}`);
        break;
      case 'privacy.mode':
        this.privacy = msg.payload;
        if (msg.payload.on) {
          this.importPreview = null;
          this.devices = null;
          this.memories = null;
          this.history = null;
          this.rememberSkillCleanup();
          this.skills = null;
          this.rememberPendingCleanup();
          this.pendingMemories = null;
          this.rememberJobCleanup();
          this.jobs = null;
          if (this.timeline) {
            this.timeline = {
              ...this.timeline,
              events: this.timeline.events.map(({ text: _text, ...event }) => event)
            };
          }
          this.trails = {};
          this.exportWait?.(null);
          this.exportWait = null;
          this.clearPin();
          this.reader = null;
          void this.cancelPairing(); // someone else may be looking: the code goes, and stops working
        }
        this.announce(msg.payload.on ? 'Privacy mode on' : 'Privacy mode off');
        break;
      case 'clock.pong':
        break; // handled by the client's ClockSync
      case 'sync.snapshot':
        this.applySnapshot(msg.payload);
        break;
      case 'stepup.granted':
        this.stepUp = {
          token: msg.payload.token,
          expiresAt: this.transport ? this.transport.clock.toClient(msg.payload.expires_at) : msg.payload.expires_at
        };
        break;
      case 'portfolio.preview':
        if (!this.privacy.on) this.importPreview = msg.payload;
        break;
      case 'google.reauth.state':
        // Only Google's own consent page is ever offered as a link (it is built by atlas-google, never from mail).
        if (msg.payload.state !== 'consent' || CONSENT_URL_RE.test(msg.payload.consent_url)) this.reauth = msg.payload;
        break;
      case 'health.reauth.state':
        if (msg.payload.state !== 'consent' || HEALTH_CONSENT_URL_RE.test(msg.payload.consent_url)) {
          this.healthReauth = msg.payload;
        }
        break;
      case 'pairing.code':
        if (!this.privacy.on) {
          this.pairing = msg.payload;
          this.paired = null;
        }
        break;
      case 'pairing.redeemed':
        if (this.pairing?.code_id === msg.payload.code_id) {
          this.pairing = null;
          this.paired = msg.payload.device;
        }
        if (this.devices) this.devices = upsert(this.devices, msg.payload.device, (d) => d.device_id);
        this.announce(`Paired ${deviceLabel(msg.payload.device)}`);
        break;
      case 'devices.listed':
        if (!this.privacy.on) this.devices = msg.payload.devices;
        break;
      case 'task.trail':
        if (!this.privacy.on) this.trails = { ...this.trails, [msg.payload.task_id]: msg.payload };
        break;
      case 'memory.listed':
        if (!this.privacy.on) this.memories = msg.payload;
        break;
      case 'history.found':
        if (!this.privacy.on) this.history = msg.payload;
        break;
      case 'learning.timeline.listed':
        this.timeline = this.privacy.on
          ? { ...msg.payload, events: msg.payload.events.map(({ text: _text, ...event }) => event) }
          : msg.payload;
        break;
      case 'skill.listed':
        if (this.privacy.on) {
          this.skillCleanup = msg.payload.skills.map((skill) => ({ id: skill.id, status: skill.status }));
        } else {
          this.skills = msg.payload;
          this.rememberSkillCleanup();
        }
        break;
      case 'health.listed':
        this.health = msg.payload;
        break;
      case 'job.listed':
        if (this.privacy.on) {
          this.jobCleanup = msg.payload.jobs.map((job) => ({ id: job.id, status: job.status }));
        } else {
          this.jobs = msg.payload;
          this.rememberJobCleanup();
        }
        break;
      case 'job.notice':
        if (!this.privacy.on) this.notify(msg.payload.level === 'warn' ? 'warn' : 'info', msg.payload.text);
        break;
      case 'memory.review.listed':
        if (this.privacy.on) {
          this.pendingCleanup = msg.payload.items.map((item) => ({ id: item.id, kind: item.kind }));
        } else {
          this.pendingMemories = msg.payload;
          this.rememberPendingCleanup();
        }
        break;
      case 'memory.exported':
        if (this.privacy.on) {
          this.exportWait?.(null);
        } else {
          this.exportWait?.({
            filename: msg.payload.filename,
            markdown: msg.payload.markdown,
            count: msg.payload.count
          });
        }
        this.exportWait = null;
        break;
      case 'tts.audio':
        if (!this.privacy.on) this.voiceIO?.play(msg.payload);
        break;
      case 'request.result':
        if (!msg.payload.ok && !this.silent.has(msg.payload.ref_seq)) {
          this.notify('error', resultMessage(msg.payload.code, msg.payload.message));
        }
        this.silent.delete(msg.payload.ref_seq);
        break;
    }
  }

  private setOrb(p: StateChanged): void {
    const cue = this.turnCues.onState(this.orb.state, p.state, this.clientNow());
    this.orb = p;
    this.orbAt = this.clientNow();
    if (p.state === 'listening' || p.state === 'thinking') this.voiceIO?.stopPlayback(); // a new turn: stop talking
    if (p.state !== 'listening' && this.pttActive) this.endTalkLocally();
    if (cue) this.voiceIO?.cue?.(cue);
    this.announceOrb(p);
  }

  private transcriptFingerprint(t: Transcript): string {
    return `${t.utterance_id}:${t.role}:${t.text}`;
  }

  private addTranscript(t: Transcript): void {
    this.hiddenTranscript.delete(this.transcriptFingerprint(t));
    const next = this.transcript.filter((x) => !(x.utterance_id === t.utterance_id && x.role === t.role));
    this.transcript = [...next, t].slice(-MAX_TRANSCRIPT);
    if (this.streaming?.utterance_id === t.utterance_id && t.role === 'assistant') this.streaming = null;
    if (this.partial?.utterance_id === t.utterance_id) this.partial = null;
  }

  clearTranscript(): void {
    for (const t of this.transcript) {
      this.hiddenTranscript.add(this.transcriptFingerprint(t));
    }
    this.transcript = [];
    this.partial = null;
    this.streaming = null;
  }

  private onResolved(p: { action_id: string; outcome: string; code?: string }): void {
    this.resolved[p.action_id] = { outcome: p.outcome, code: p.code };
    if (p.outcome === 'approved') {
      this.approved[p.action_id] = true;
      return;
    }
    const pending = this.actions.find((a) => a.action_id === p.action_id);
    if (p.outcome === 'executed' || p.outcome === 'failed' || p.outcome === 'denied' || p.outcome === 'expired' || p.outcome === 'withdrawn') {
      this.actions = this.actions.filter((a) => a.action_id !== p.action_id);
      delete this.approved[p.action_id];
    }
    if (p.outcome === 'failed') this.notify('error', `Action failed${p.code ? ` (${p.code})` : ''}.`);
    if (p.outcome === 'executed') {
      // Mirror the failure toast: executed used to clear the card with no feedback.
      const summary = pending && !pending.redacted ? safeText(pending.summary, 100) : null;
      const kind = pending && !pending.redacted ? pending.kind : null;
      const done =
        kind === 'email.send'
          ? 'Email sent successfully'
          : kind === 'discord.post'
            ? 'Discord message posted successfully'
            : 'Action completed successfully';
      const text = summary ? `${done}: ${summary}` : `${done}.`;
      this.notify('info', text);
      this.announce(text);
    }
    // Unknown outcomes (newer MINOR revision) change nothing and are ignored.
  }

  /** Portfolio alert ids already seen on this page (the chime and the announcement are once per id). */
  private seenPortfolioAlerts: readonly string[] = []; // at most 10 (events.v1)

  /** New portfolio alerts: chime and announce (PLAN.md §2.16). The redacted panel (privacy mode) has none. */
  private onPortfolioAlerts(p: PanelUpdate | undefined, live: boolean): void {
    const data = p && !p.redacted ? (p.data as PortfolioData) : null;
    const alerts = data && !data.locked ? (data.alerts ?? []) : [];
    const fresh = alerts.filter((a) => !this.seenPortfolioAlerts.includes(a.alert_id));
    this.seenPortfolioAlerts = alerts.map((a) => a.alert_id);
    const newest = fresh.at(-1);
    if (!live || !newest || this.privacy.on) return;
    this.voiceIO?.chime?.();
    this.announce(`Portfolio alert: ${safeText(newest.symbol, 12)} ${safeText(newest.message, 120)}`);
  }

  /** A sync.snapshot is a full reset of everything the server owns. */
  applySnapshot(s: SyncSnapshot): void {
    this.server = s.server;
    this.device = s.device;
    this.orb = s.state;
    this.orbAt = this.clientNow();
    this.host = s.host;
    this.privacy = s.privacy;
    this.panels = Object.fromEntries(s.panels.map((p) => [p.panel_id, p]));
    this.onPortfolioAlerts(this.panels.portfolio, false); // what was already there on (re)connect doesn't chime
    this.importPreview = null; // never part of a snapshot: a reconnect (or a privacy change) closes it
    this.reauth = null; // likewise; the flow runs out on its own after 10 minutes
    if (s.privacy.on) {
      // A pairing code survives a resync (the server still tells this device when it's used), but not privacy mode.
      this.pairing = null;
      this.devices = null;
      this.memories = null;
      this.history = null;
      this.rememberSkillCleanup();
      this.skills = null;
      this.rememberPendingCleanup();
      this.pendingMemories = null;
      this.trails = {};
      this.clearPin();
      this.reader = null;
    }
    this.actions = [...s.actions];
    const live = s.actions.map((a) => a.action_id);
    this.approved = Object.fromEntries(Object.entries(this.approved).filter(([id]) => live.includes(id)));
    this.tasks = [...s.tasks];
    this.alerts = [...s.alerts];
    this.transcript = s.transcript.filter((t) => !this.hiddenTranscript.has(this.transcriptFingerprint(t)));
    this.layouts = { ...s.layouts };
    this.partial = null;
    this.streaming = null;
    this.audio.tts.clear();
    this.audio.mic.clear();
    this.pttActive = this.pttActive && s.state.state === 'listening';
    this.synced = true;
    this.announceOrb(s.state);
  }

  // --- notices and announcements -----------------------------------------------------------------

  announce(text: string): void {
    this.announcement = text;
  }

  /** Announce an orb state once; the 1 Hz wake-progress updates don't repeat it. */
  private announceOrb(p: StateChanged): void {
    const text = announceText(p);
    if (text !== this.lastOrbAnnouncement) this.announce(text);
    this.lastOrbAnnouncement = text;
  }

  notify(level: Notice['level'], text: string): void {
    const id = ++this.noticeSeq;
    this.notices = [...this.notices, { id, level, text }].slice(-4);
    setTimeout(() => this.dismissNotice(id), 9000);
  }

  dismissNotice(id: number): void {
    this.notices = this.notices.filter((n) => n.id !== id);
  }

  dismissAlert(id: string): void {
    this.dismissedAlerts[id] = true;
  }

  // --- outbound ---------------------------------------------------------------------------------------

  private async ask<T extends ClientType>(
    type: T,
    payload: ClientPayloads[T],
    opts: { silent?: boolean; until?: (m: ServerMessage) => boolean; timeoutMs?: number } = {}
  ): Promise<Outcome> {
    const t = this.transport;
    if (!t?.isOpen) return fail('NO_CONNECTION', 'Not connected to ATLAS core.');
    const m = await t.request(type, payload, {
      until: opts.until,
      timeoutMs: opts.timeoutMs,
      onSent: (seq) => {
        if (opts.silent) this.silent.add(seq);
      }
    });
    if (!m) return fail('NO_RESPONSE', 'No response from ATLAS core.');
    if (m.type === 'request.result') {
      return m.payload.ok
        ? { ok: true, message: '' }
        : { ok: false, code: m.payload.code, message: resultMessage(m.payload.code, m.payload.message) };
    }
    return { ok: true, message: '' };
  }

  async sendText(text: string, opts: { pin?: boolean } = {}): Promise<Outcome> {
    // User gesture: unlock TTS so "Speak typed replies" can play when Talk was never pressed.
    this.voiceIO?.unlock();
    this.turnCues.asked(this.clientNow());
    const usePin = opts.pin !== false;
    const resource = !usePin || this.privacy.on ? null : (this.pin?.resource ?? null);
    return this.ask('text.input', { text: withPin(text, resource), units: this.replyUnits() }, { silent: false });
  }

  async setPin(pin: HudPin): Promise<void> {
    if (this.privacy.on) return;
    this.pin = pin;
    const ok = await this.runPin(pin.resource);
    if (!ok && this.pin?.resource === pin.resource) {
      this.pin = null;
      this.notify('error', 'Could not pin that item for Talk. Try again.');
    }
  }

  clearPin(): void {
    this.pin = null;
    void this.runPin(null);
  }

  /** Queue one /api/pin write. Later writes wait, so a clear cannot lose to an earlier set. */
  private runPin(resource: string | null): Promise<boolean> {
    if (this.privacy.on) return Promise.resolve(resource === null);
    const op = this.pinOp.then(
      () => applyHudPin(resource),
      () => applyHudPin(resource)
    );
    this.pinOp = op.then(
      (ok) => ok,
      () => false
    );
    this.pinSync = this.pinOp.then(() => undefined);
    return op;
  }

  /**
   * Make the server pin match About. An empty local pin still clears /api/pin, so a leftover
   * spoken pin cannot attach after unpin, reload, or privacy mode.
   */
  private async syncSpokenPin(): Promise<boolean> {
    // Privacy mode already cleared the server pin and refuses /api/pin. Voice turns still run.
    if (this.privacy.on) return true;
    for (let i = 0; i < 3; i++) {
      if (this.pinSync) await this.pinSync;
      if (this.privacy.on) return true;
      const resource = this.pin?.resource ?? null;
      const ok = await this.runPin(resource);
      if (!ok) {
        if (resource && this.pin?.resource === resource) {
          this.pin = null;
          this.notify('error', 'Could not pin that item for Talk. Try again.');
        } else if (!resource) {
          this.notify('error', 'Could not clear the spoken pin. Try Talk again.');
        }
        return false;
      }
      const now = this.privacy.on ? null : (this.pin?.resource ?? null);
      if (this.privacy.on || now === resource) return true;
    }
    return false;
  }

  /** Drop a leftover server pin after reload so About and /api/pin stay in sync. */
  resetSpokenPin(): void {
    this.pin = null;
    this.reader = null;
    this.clearPin();
  }

  openReader(pin: HudPin): void {
    if (this.privacy.on) return;
    this.reader = pin;
    void this.setPin(pin);
  }

  closeReader(): void {
    this.reader = null;
  }

  // --- tap-to-talk (ADR 0003) -------------------------------------------------------------------------

  /** The Talk button: tap once and speak; the turn ends when you stop talking (or tap again). */
  async togglePtt(): Promise<void> {
    if (this.pttActive || this.talkStarting || this.talkBusy) await this.stopTalk();
    else await this.startTalk('tap');
  }

  /**
   * Start a recording. The microphone opens at once (so the first word isn't lost while ptt.start travels);
   * its chunks are held until the server accepts, then sent as ptt.audio, 100 ms each, with no reply expected.
   */
  async startTalk(mode: 'hold' | 'tap' = 'hold'): Promise<void> {
    if (this.pttActive || this.talkStarting || this.talkBusy) return;
    this.talkCancel = false;
    this.talkBusy = true;
    let done!: () => void;
    this.talkStarting = new Promise<void>((resolve) => (done = resolve));
    try {
      // User gesture: unlock playback and open the mic before any await (Safari, first word).
      this.voiceIO?.unlock();
      this.voiceIO?.stopPlayback();
      const talk = {
        chunk: 0,
        accepted: false,
        queued: [] as string[],
        timer: null as ReturnType<typeof setTimeout> | null,
        endpoint: mode === 'tap' ? new Endpointer() : null
      };
      this.talk = talk;
      const mic = this.voiceIO?.startMic((c) => this.onMicChunk(talk, c));
      // Pin is attached when the spoken turn is planned, after transcription. Register it before ptt.start.
      if (!(await this.syncSpokenPin())) {
        if (this.talk === talk) this.endTalkLocally();
        return;
      }
      if (this.talkCancel) {
        if (this.talk === talk) this.endTalkLocally();
        return;
      }
      this.turnCues.asked(this.clientNow());
      const r = await this.ask('ptt.start', { units: this.replyUnits() });
      const micError = mic ? await mic : null;
      if (this.talkCancel) {
        if (this.talk === talk) this.endTalkLocally();
        if (r.ok) await this.ask('ptt.stop', { cancel: true }, { silent: true });
        return;
      }
      if (!r.ok || this.talk !== talk) {
        if (this.talk === talk) this.endTalkLocally();
        return;
      }
      if (micError) {
        this.endTalkLocally();
        this.notify('error', MIC_ERRORS[micError]);
        await this.ask('ptt.stop', { cancel: true }, { silent: true });
        return;
      }
      talk.accepted = true;
      for (const pcm of talk.queued.splice(0)) this.sendAudio(talk, pcm);
      talk.timer = setTimeout(() => void this.stopTalk(), MAX_TALK_MS);
      this.pttActive = true;
      this.voiceIO?.cue?.('listen'); // only now is the microphone open and accepted
    } finally {
      this.talkStarting = null;
      this.talkBusy = false;
      done();
    }
  }

  /** Stop recording and have it transcribed, or throw it away (`cancel`). */
  async stopTalk(cancel = false): Promise<void> {
    if (this.talkStarting) {
      if (cancel) this.talkCancel = true;
      await this.talkStarting;
    }
    const talk = this.talk;
    if (!talk || !this.pttActive) return;
    this.endTalkLocally(); // flushes the last partial chunk while talk.accepted is still true
    await this.ask('ptt.stop', cancel ? { cancel: true } : {});
  }

  private onMicChunk(talk: NonNullable<HudStore['talk']>, c: { pcm: string; levels: number[] }): void {
    this.audio.mic.push(this.serverNow(), 16, c.levels);
    if (this.talk !== talk) return;
    if (talk.accepted) this.sendAudio(talk, c.pcm);
    const ended = talk.endpoint?.push(c.levels, 16) ?? null;
    if (ended === 'end') void this.stopTalk();
    else if (ended === 'no-speech') {
      this.notify('info', "I didn't hear anything. Tap Talk and speak, or type below.");
      void this.stopTalk(true);
    }
    else if (talk.queued.length < 40) talk.queued.push(c.pcm); // at most 4 s before the server answers
  }

  private sendAudio(talk: NonNullable<HudStore['talk']>, pcm: string): void {
    this.transport?.send('ptt.audio', { chunk: talk.chunk++, pcm });
  }

  private endTalkLocally(): void {
    const talk = this.talk;
    if (talk?.timer) clearTimeout(talk.timer);
    this.voiceIO?.stopMic();
    this.talk = null;
    this.pttActive = false;
  }

  async killTask(taskId: string): Promise<Outcome> {
    return this.ask('task.kill', { task_id: taskId });
  }

  /** Ask for a research task's trail; it arrives as `task.trail` (remote devices, not in privacy mode). */
  async loadTrail(taskId: string): Promise<Outcome> {
    return this.ask('task.trail.get', { task_id: taskId }, { silent: true });
  }

  async killAll(): Promise<Outcome> {
    return this.ask('killswitch.all', {});
  }

  async unlockPortfolio(passphrase: string): Promise<Outcome> {
    return this.ask('portfolio.unlock', { passphrase }, { silent: true });
  }

  /**
   * Send a Fidelity Positions CSV's text for a preview (PLAN.md §2.16). The text goes over this WebSocket to
   * atlas-market only and is not kept here; the preview arrives as `importPreview`.
   */
  async importPortfolio(csv: string): Promise<Outcome> {
    if (!csv.trim()) return fail('IMPORT_INVALID', 'That file is empty.');
    if (csv.length > MAX_IMPORT_CHARS || new TextEncoder().encode(JSON.stringify(csv)).length > MAX_IMPORT_FRAME_BYTES) {
      return fail('IMPORT_INVALID', 'That file is too large for a positions export.');
    }
    this.importPreview = null;
    return this.ask('portfolio.import', { csv }, { silent: true });
  }

  /** Save (consumes the step-up token: one save per PIN entry) or discard the pending import. */
  async decideImport(decision: 'save' | 'discard'): Promise<Outcome> {
    const preview = this.importPreview;
    if (!preview) return fail('UNKNOWN_IMPORT', REQUEST_RESULT_MESSAGES.UNKNOWN_IMPORT ?? 'Nothing to save.');
    if (decision === 'discard') {
      this.importPreview = null;
      const r = await this.ask('portfolio.import.decide', { import_id: preview.import_id, decision }, { silent: true });
      return r.ok || r.code === 'UNKNOWN_IMPORT' ? { ok: true, message: '' } : r;
    }
    if (!this.stepUp || !this.stepUpValid) return fail('STEP_UP_REQUIRED', REQUEST_RESULT_MESSAGES.STEP_UP_REQUIRED ?? 'Enter your PIN.');
    const token = this.stepUp.token;
    this.stepUp = null;
    const r = await this.ask('portfolio.import.decide', { import_id: preview.import_id, decision, step_up_token: token }, { silent: true });
    if (r.ok || r.code === 'UNKNOWN_IMPORT') this.importPreview = null;
    return r;
  }

  /**
   * One alert-rule change (events.v1 1.7.0): add, remove, or the default for every holding. No PIN; atlas-market
   * checks the values (RULE_INVALID) and the Portfolio panel republishes with the new rules.
   */
  async changeAlertRule(change: PortfolioAlertRule): Promise<Outcome> {
    if (change.change === 'add') {
      if (!SYMBOL_RE.test(change.symbol)) return fail('RULE_INVALID', 'Enter a ticker symbol, like NVDA.');
      if (!RULE_VALUE_RE.test(change.value) || Number(change.value) <= 0) return fail('RULE_INVALID', 'Enter a number above 0.');
    } else if (change.change === 'default' && change.move_pct !== null) {
      if (!RULE_VALUE_RE.test(change.move_pct) || Number(change.move_pct) <= 0 || Number(change.move_pct) > 100) {
        return fail('RULE_INVALID', 'Enter a percentage from 0 to 100.');
      }
    }
    return this.ask('portfolio.alert_rule', change, { silent: true });
  }

  /**
   * One quote round now if credits remain (events.v1 1.9.0). The socket client waits 120 s and then,
   * if the round is still running, answers ok rather than NOT_AVAILABLE (owner 2026-12-02). This wait
   * is longer than that so the button hears that answer. Panels update when the round finishes.
   */
  async refreshMarkets(): Promise<Outcome> {
    return this.ask('markets.refresh', {}, { silent: true, timeoutMs: 130_000 });
  }

  /**
   * Reconnect Google (events.v1 1.8.0, PLAN §2.10): start a flow; `reauth` then holds Google's consent link. After
   * consent the browser lands on a 127.0.0.1 page that won't load (unless it's the machine ATLAS runs on, which
   * finishes on its own); `finishReauth` sends that address with the PIN.
   */
  async startReauth(): Promise<Outcome> {
    this.reauth = null;
    return this.ask('google.reauth', { step: 'start' }, { silent: true });
  }

  /** The pasted address and the step-up token (consumed: one finish per PIN entry). */
  async finishReauth(address: string): Promise<Outcome> {
    const flow = this.reauth;
    if (!flow || flow.state !== 'consent') return fail('UNKNOWN_FLOW', REQUEST_RESULT_MESSAGES.UNKNOWN_FLOW ?? 'Start again.');
    const url = address.trim();
    if (!REDIRECT_RE.test(url) || url.length > 2048) {
      return fail('REAUTH_INVALID', REQUEST_RESULT_MESSAGES.REAUTH_INVALID ?? 'Paste the address from the browser.');
    }
    if (!this.stepUp || !this.stepUpValid) return fail('STEP_UP_REQUIRED', REQUEST_RESULT_MESSAGES.STEP_UP_REQUIRED ?? 'Enter your PIN.');
    const token = this.stepUp.token;
    this.stepUp = null;
    return this.ask('google.reauth', { step: 'finish', flow_id: flow.flow_id, redirect_url: url, step_up_token: token }, { silent: true });
  }

  async cancelReauth(): Promise<void> {
    const flow = this.reauth;
    this.reauth = null;
    if (flow && flow.state === 'consent') await this.ask('google.reauth', { step: 'cancel', flow_id: flow.flow_id }, { silent: true });
  }

  /** Reconnect Withings or Oura (events.v1 1.13.0). Hevy uses a stored API key, not this flow. */
  async startHealthReauth(vendor: HealthVendor): Promise<Outcome> {
    this.healthReauth = null;
    return this.ask('health.reauth', { step: 'start', vendor }, { silent: true });
  }

  async finishHealthReauth(address: string): Promise<Outcome> {
    const flow = this.healthReauth;
    if (!flow || flow.state !== 'consent') {
      return fail('UNKNOWN_FLOW', REQUEST_RESULT_MESSAGES.UNKNOWN_FLOW ?? 'Start again.');
    }
    const url = address.trim();
    if (!REDIRECT_RE.test(url) || url.length > 2048) {
      return fail('REAUTH_INVALID', REQUEST_RESULT_MESSAGES.REAUTH_INVALID ?? 'Paste the address from the browser.');
    }
    if (!this.stepUp || !this.stepUpValid) {
      return fail('STEP_UP_REQUIRED', REQUEST_RESULT_MESSAGES.STEP_UP_REQUIRED ?? 'Enter your PIN.');
    }
    const token = this.stepUp.token;
    this.stepUp = null;
    return this.ask(
      'health.reauth',
      {
        step: 'finish',
        vendor: flow.vendor,
        flow_id: flow.flow_id,
        redirect_url: url,
        step_up_token: token
      },
      { silent: true }
    );
  }

  async cancelHealthReauth(): Promise<void> {
    const flow = this.healthReauth;
    this.healthReauth = null;
    if (flow && flow.state === 'consent') {
      await this.ask(
        'health.reauth',
        { step: 'cancel', vendor: flow.vendor, flow_id: flow.flow_id },
        { silent: true }
      );
    }
  }

  // --- devices (events.v1 1.10.0) -------------------------------------------------------------------

  /** Make a one-time code for a new device. Needs the PIN (the token is consumed: one code per PIN entry). */
  async createPairing(role: DeviceRole, name: string): Promise<Outcome> {
    const deviceName = name.trim().slice(0, MAX_DEVICE_NAME);
    if (!this.stepUp || !this.stepUpValid) return fail('STEP_UP_REQUIRED', REQUEST_RESULT_MESSAGES.STEP_UP_REQUIRED ?? 'Enter your PIN.');
    const token = this.stepUp.token;
    this.stepUp = null;
    this.pairing = null;
    this.paired = null;
    const payload = deviceName ? { role, device_name: deviceName, step_up_token: token } : { role, step_up_token: token };
    return this.ask('pairing.create', payload, { silent: true });
  }

  /** Stop the shown code from working (Cancel, closing the dialog, privacy mode). Quiet if it already ended. */
  async cancelPairing(): Promise<void> {
    const code = this.pairing;
    this.pairing = null;
    if (code) await this.ask('pairing.cancel', { code_id: code.code_id }, { silent: true });
  }

  /** Forget a used or expired code's dialog state. */
  dismissPairing(): void {
    this.paired = null;
    if (this.pairing && this.pairing.expires_at <= this.serverNow()) this.pairing = null;
  }

  async listDevices(): Promise<Outcome> {
    return this.ask('device.list', {}, { silent: true });
  }

  /** Unpair a device (not this one). Needs the PIN; its connections close at once. */
  async revokeDevice(deviceId: string): Promise<Outcome> {
    if (deviceId === this.device?.device_id) return fail('FORBIDDEN_DEVICE', "You can't revoke the device you're using.");
    if (!this.stepUp || !this.stepUpValid) return fail('STEP_UP_REQUIRED', REQUEST_RESULT_MESSAGES.STEP_UP_REQUIRED ?? 'Enter your PIN.');
    const token = this.stepUp.token;
    this.stepUp = null;
    const r = await this.ask('device.revoke', { device_id: deviceId, step_up_token: token }, { silent: true });
    if (r.ok && this.devices) this.devices = this.devices.filter((d) => d.device_id !== deviceId);
    return r;
  }

  /**
   * Download memories as markdown (events.v1 1.14.0). Needs the PIN. Refused in privacy mode and
   * on a device that is not remote. The file is returned to the caller and not kept here.
   */
  async exportMemories(): Promise<Outcome & { file?: MemoryExportFile }> {
    if (this.privacy.on) return fail('PRIVACY_MODE', 'Privacy mode is on. Leave it before exporting memories.');
    if (this.device?.role !== 'remote') return fail('FORBIDDEN_DEVICE', "This device can't export memories.");
    if (!this.stepUp || !this.stepUpValid) return fail('STEP_UP_REQUIRED', REQUEST_RESULT_MESSAGES.STEP_UP_REQUIRED ?? 'Enter your PIN.');
    const token = this.stepUp.token;
    this.stepUp = null;
    const pending = new Promise<MemoryExportFile | null>((resolve) => {
      this.exportWait = resolve;
    });
    const r = await this.ask('memory.export', { format: 'markdown', step_up_token: token }, { silent: true });
    if (!r.ok) {
      this.exportWait = null;
      return r;
    }
    const file = await Promise.race([
      pending,
      new Promise<MemoryExportFile | null>((resolve) => setTimeout(() => resolve(null), 10_000))
    ]);
    this.exportWait = null;
    if (!file) {
      if (this.privacy.on) return fail('PRIVACY_MODE', 'Privacy mode is on. Leave it before exporting memories.');
      return fail('NO_RESPONSE', 'ATLAS did not send the export.');
    }
    return { ok: true, message: '', file };
  }

  // --- the Memory tab (events.v1 1.15.0) --------------------------------------------------------------

  /** Remote devices only: the kiosk is a wall display and does not list what is stored. */
  get canManageMemories(): boolean {
    return this.device?.role === 'remote';
  }

  /** Ask for the rows and settings; they arrive as `memory.listed`. Refused in privacy mode. */
  async listMemories(): Promise<Outcome> {
    if (this.privacy.on) return fail('PRIVACY_MODE', 'Privacy mode is on. Leave it to see memories.');
    return this.ask('memory.list', {}, { silent: true });
  }

  /** Forget one row. Allowed in privacy mode (it only deletes). */
  async forgetMemory(id: string): Promise<Outcome> {
    const r = await this.ask('memory.forget', { id }, { silent: true });
    if ((r.ok || r.code === 'UNKNOWN_MEMORY') && this.memories) {
      this.memories = { ...this.memories, rows: this.memories.rows.filter((row) => row.id !== id) };
    }
    return r;
  }

  async pinMemory(id: string, pinned: boolean): Promise<Outcome> {
    const r = await this.ask('memory.pin', { id, pinned }, { silent: true });
    if (r.ok) await this.listMemories(); // the server sets the new expiry
    return r;
  }

  async editMemory(id: string, text: string): Promise<Outcome> {
    const clean = text.split(/\s+/).filter(Boolean).join(' ');
    if (!clean) return fail('INVALID_MESSAGE', 'A memory needs some text.');
    if (clean.length > MAX_MEMORY_EDIT) return fail('INVALID_MESSAGE', `Keep it under ${MAX_MEMORY_EDIT} characters.`);
    if (clean.includes('$')) return fail('INVALID_MESSAGE', "A memory can't contain '$'.");
    const r = await this.ask('memory.edit', { id, text: clean }, { silent: true });
    if (r.ok) await this.listMemories();
    return r;
  }

  /** Change one or more settings. Allowed in privacy mode: it shows no rows. */
  async setMemorySettings(changes: MemorySettingsSet): Promise<Outcome> {
    if (Object.keys(changes).length === 0) return { ok: true, message: '' };
    const r = await this.ask('memory.settings', changes, { silent: true });
    if (r.ok && this.memories) this.memories = { ...this.memories, settings: { ...this.memories.settings, ...changes } };
    return r;
  }

  /** Delete every row. Needs the PIN (the token is spent). Allowed in privacy mode. */
  async wipeMemories(): Promise<Outcome> {
    if (!this.stepUp || !this.stepUpValid) return fail('STEP_UP_REQUIRED', REQUEST_RESULT_MESSAGES.STEP_UP_REQUIRED ?? 'Enter your PIN.');
    const token = this.stepUp.token;
    this.stepUp = null;
    const r = await this.ask('memory.wipe', { step_up_token: token }, { silent: true });
    if (r.ok && this.memories) this.memories = { ...this.memories, rows: [], truncated: false };
    return r;
  }

  /** Search or list conversation history. Refused in privacy mode. */
  async searchHistory(query = ''): Promise<Outcome> {
    if (this.privacy.on) return fail('PRIVACY_MODE', 'Privacy mode is on. Leave it to see conversation history.');
    const payload = query.trim() ? { query: query.trim().slice(0, 200) } : {};
    return this.ask('history.search', payload, { silent: true });
  }

  async forgetHistory(id: string): Promise<Outcome> {
    const r = await this.ask('history.forget', { id }, { silent: true });
    if ((r.ok || r.code === 'UNKNOWN_HISTORY') && this.history) {
      this.history = { ...this.history, turns: this.history.turns.filter((turn) => turn.id !== id) };
    }
    return r;
  }

  get canManageSkills(): boolean {
    return this.device?.role === 'remote';
  }

  async listSkills(): Promise<Outcome> {
    if (this.privacy.on) return fail('PRIVACY_MODE', 'Privacy mode is on. Leave it to see skills.');
    return this.ask('skill.list', {}, { silent: true });
  }

  private rememberSkillCleanup(): void {
    if (!this.skills) return;
    this.skillCleanup = this.skills.skills.map((skill) => ({ id: skill.id, status: skill.status }));
  }

  async approveSkill(id: string): Promise<Outcome> {
    if (!this.stepUp || !this.stepUpValid) return fail('STEP_UP_REQUIRED', REQUEST_RESULT_MESSAGES.STEP_UP_REQUIRED ?? 'Enter your PIN.');
    const token = this.stepUp.token;
    this.stepUp = null;
    const r = await this.ask('skill.approve', { id, step_up_token: token }, { silent: true });
    if (r.ok && this.skills) {
      this.skills = {
        ...this.skills,
        skills: this.skills.skills.map((skill) => (skill.id === id ? { ...skill, status: 'active' } : skill)),
        pending_count: Math.max(0, this.skills.pending_count - 1)
      };
      this.rememberSkillCleanup();
    }
    return r;
  }

  async editSkill(id: string, changes: Omit<SkillEdit, 'id' | 'step_up_token'>): Promise<Outcome> {
    if (!this.stepUp || !this.stepUpValid) return fail('STEP_UP_REQUIRED', REQUEST_RESULT_MESSAGES.STEP_UP_REQUIRED ?? 'Enter your PIN.');
    const token = this.stepUp.token;
    this.stepUp = null;
    return this.ask('skill.edit', { id, step_up_token: token, ...changes }, { silent: true });
  }

  async rejectSkill(id: string): Promise<Outcome> {
    const r = await this.ask('skill.reject', { id }, { silent: true });
    if (r.ok || r.code === 'UNKNOWN_SKILL') {
      if (this.skills) {
        this.skills = {
          ...this.skills,
          skills: this.skills.skills.filter((skill) => skill.id !== id),
          pending_count: Math.max(0, this.skills.pending_count - 1)
        };
      }
      if (this.skillCleanup) this.skillCleanup = this.skillCleanup.filter((skill) => skill.id !== id);
    }
    return r;
  }

  async disableSkill(id: string, disabled: boolean): Promise<Outcome> {
    const r = await this.ask('skill.disable', { id, disabled }, { silent: true });
    if (r.ok && this.skillCleanup) {
      this.skillCleanup = this.skillCleanup.map((skill) =>
        skill.id === id ? { ...skill, status: disabled ? 'disabled' : 'active' } : skill
      );
    }
    return r;
  }

  async restoreSkill(id: string): Promise<Outcome> {
    const r = await this.ask('skill.restore', { id }, { silent: true });
    if (r.ok && this.skills) {
      this.skills = {
        ...this.skills,
        skills: this.skills.skills.map((skill) => (skill.id === id ? { ...skill, status: 'active' } : skill))
      };
      this.rememberSkillCleanup();
    }
    if (r.ok && this.skillCleanup) {
      this.skillCleanup = this.skillCleanup.map((skill) => (skill.id === id ? { ...skill, status: 'active' } : skill));
    }
    return r;
  }

  async dismissDuplicate(id: string): Promise<Outcome> {
    const r = await this.ask('skill.duplicate.dismiss', { id }, { silent: true });
    if ((r.ok || r.code === 'UNKNOWN_PENDING') && this.skills) {
      this.skills = { ...this.skills, duplicates: this.skills.duplicates.filter((row) => row.id !== id) };
    }
    return r;
  }

  get canSeeTimeline(): boolean {
    return this.device?.role === 'remote';
  }

  async listTimeline(kind?: 'memory' | 'skill'): Promise<Outcome> {
    return this.ask('learning.timeline', kind ? { kind } : {}, { silent: true });
  }

  async deleteSkill(id: string): Promise<Outcome> {
    if (!this.stepUp || !this.stepUpValid) return fail('STEP_UP_REQUIRED', REQUEST_RESULT_MESSAGES.STEP_UP_REQUIRED ?? 'Enter your PIN.');
    const token = this.stepUp.token;
    this.stepUp = null;
    const r = await this.ask('skill.delete', { id, step_up_token: token }, { silent: true });
    if (r.ok || r.code === 'UNKNOWN_SKILL') {
      if (this.skills) this.skills = { ...this.skills, skills: this.skills.skills.filter((skill) => skill.id !== id) };
      if (this.skillCleanup) this.skillCleanup = this.skillCleanup.filter((skill) => skill.id !== id);
    }
    return r;
  }

  async listPendingMemories(): Promise<Outcome> {
    if (this.privacy.on) return fail('PRIVACY_MODE', 'Privacy mode is on. Leave it to see pending memories.');
    return this.ask('memory.review.list', {}, { silent: true });
  }

  private rememberPendingCleanup(): void {
    if (!this.pendingMemories) return;
    this.pendingCleanup = this.pendingMemories.items.map((item) => ({ id: item.id, kind: item.kind }));
  }

  async approvePendingMemory(id: string, text?: string): Promise<Outcome> {
    if (!this.stepUp || !this.stepUpValid) return fail('STEP_UP_REQUIRED', REQUEST_RESULT_MESSAGES.STEP_UP_REQUIRED ?? 'Enter your PIN.');
    const token = this.stepUp.token;
    this.stepUp = null;
    const payload = text ? { id, step_up_token: token, text } : { id, step_up_token: token };
    const r = await this.ask('memory.review.approve', payload, { silent: true });
    if (r.ok && this.pendingMemories) {
      this.pendingMemories = {
        ...this.pendingMemories,
        items: this.pendingMemories.items.filter((item) => item.id !== id),
        pending_count: Math.max(0, this.pendingMemories.pending_count - 1)
      };
      this.rememberPendingCleanup();
    }
    return r;
  }

  async rejectPendingMemory(id: string): Promise<Outcome> {
    const r = await this.ask('memory.review.reject', { id }, { silent: true });
    if (r.ok || r.code === 'UNKNOWN_PENDING') {
      if (this.pendingMemories) {
        this.pendingMemories = {
          ...this.pendingMemories,
          items: this.pendingMemories.items.filter((item) => item.id !== id),
          pending_count: Math.max(0, this.pendingMemories.pending_count - 1)
        };
      }
      if (this.pendingCleanup) this.pendingCleanup = this.pendingCleanup.filter((item) => item.id !== id);
    }
    return r;
  }

  get canSeeHealth(): boolean {
    return this.device?.role === 'remote' || this.device?.role === 'kiosk';
  }

  get canChangeHealthSettings(): boolean {
    return this.device?.role === 'remote';
  }

  async getHealth(): Promise<Outcome> {
    return this.ask('health.get', {}, { silent: true });
  }

  async setHealthAlerts(alerts_enabled: boolean): Promise<Outcome> {
    if (!this.stepUp || !this.stepUpValid) return fail('STEP_UP_REQUIRED', REQUEST_RESULT_MESSAGES.STEP_UP_REQUIRED ?? 'Enter your PIN.');
    const token = this.stepUp.token;
    this.stepUp = null;
    return this.ask('health.settings', { alerts_enabled, step_up_token: token }, { silent: true });
  }

  get canManageJobs(): boolean {
    return this.device?.role === 'remote';
  }

  async listJobs(): Promise<Outcome> {
    if (this.privacy.on) return fail('PRIVACY_MODE', 'Privacy mode is on. Leave it to see jobs.');
    return this.ask('job.list', {}, { silent: true });
  }

  private rememberJobCleanup(): void {
    if (!this.jobs) return;
    this.jobCleanup = this.jobs.jobs.map((job) => ({ id: job.id, status: job.status }));
  }

  async approveJob(id: string): Promise<Outcome> {
    if (!this.stepUp || !this.stepUpValid) return fail('STEP_UP_REQUIRED', REQUEST_RESULT_MESSAGES.STEP_UP_REQUIRED ?? 'Enter your PIN.');
    const token = this.stepUp.token;
    this.stepUp = null;
    const r = await this.ask('job.approve', { id, step_up_token: token }, { silent: true });
    if (r.ok && this.jobs) {
      this.jobs = {
        ...this.jobs,
        jobs: this.jobs.jobs.map((job) => (job.id === id ? { ...job, status: 'active' } : job)),
        pending_count: Math.max(0, this.jobs.pending_count - 1)
      };
      this.rememberJobCleanup();
    }
    return r;
  }

  async editJob(id: string, changes: Omit<JobEdit, 'id' | 'step_up_token'>): Promise<Outcome> {
    if (!this.stepUp || !this.stepUpValid) return fail('STEP_UP_REQUIRED', REQUEST_RESULT_MESSAGES.STEP_UP_REQUIRED ?? 'Enter your PIN.');
    const token = this.stepUp.token;
    this.stepUp = null;
    return this.ask('job.edit', { id, step_up_token: token, ...changes }, { silent: true });
  }

  async pauseJob(id: string, paused: boolean): Promise<Outcome> {
    const r = await this.ask('job.pause', { id, paused }, { silent: true });
    if (r.ok && this.jobCleanup) {
      this.jobCleanup = this.jobCleanup.map((job) => (job.id === id ? { ...job, status: paused ? 'paused' : 'active' } : job));
    }
    return r;
  }

  async rejectJob(id: string): Promise<Outcome> {
    const r = await this.ask('job.reject', { id }, { silent: true });
    if (r.ok || r.code === 'UNKNOWN_JOB') {
      if (this.jobs) {
        this.jobs = {
          ...this.jobs,
          jobs: this.jobs.jobs.filter((job) => job.id !== id),
          pending_count: Math.max(0, this.jobs.pending_count - 1)
        };
      }
      if (this.jobCleanup) this.jobCleanup = this.jobCleanup.filter((job) => job.id !== id);
    }
    return r;
  }

  async deleteJob(id: string): Promise<Outcome> {
    if (!this.stepUp || !this.stepUpValid) return fail('STEP_UP_REQUIRED', REQUEST_RESULT_MESSAGES.STEP_UP_REQUIRED ?? 'Enter your PIN.');
    const token = this.stepUp.token;
    this.stepUp = null;
    const r = await this.ask('job.delete', { id, step_up_token: token }, { silent: true });
    if (r.ok || r.code === 'UNKNOWN_JOB') {
      if (this.jobs) this.jobs = { ...this.jobs, jobs: this.jobs.jobs.filter((job) => job.id !== id) };
      if (this.jobCleanup) this.jobCleanup = this.jobCleanup.filter((job) => job.id !== id);
    }
    return r;
  }

  async wipeHistory(): Promise<Outcome> {
    if (!this.stepUp || !this.stepUpValid) return fail('STEP_UP_REQUIRED', REQUEST_RESULT_MESSAGES.STEP_UP_REQUIRED ?? 'Enter your PIN.');
    const token = this.stepUp.token;
    this.stepUp = null;
    const r = await this.ask('history.wipe', { step_up_token: token }, { silent: true });
    if (r.ok) this.history = { turns: [], truncated: false };
    return r;
  }

  /** Verify the step-up PIN. On success `stepUp` holds the token (valid 60 s). */
  async verifyPin(pin: string): Promise<Outcome> {
    const r = await this.ask('stepup.verify', { pin }, { silent: true, until: (m) => m.type === 'stepup.granted' });
    if (r.ok && !this.stepUpValid) return fail('NO_TOKEN', 'The server did not grant a token.');
    return r;
  }

  async setPrivacy(on: boolean): Promise<Outcome> {
    const payload = !on && this.stepUpValid && this.stepUp ? { on, step_up_token: this.stepUp.token } : { on };
    return this.ask('privacy.set', payload, { silent: true });
  }

  /**
   * Send an approval decision. `hash` must be the SHA-256 the HUD computed itself from payload_canonical.
   * Consumes the step-up token (one decision per PIN entry).
   */
  async decide(actionId: string, decision: 'approve' | 'deny', hash: string): Promise<Outcome> {
    if (!this.stepUp || !this.stepUpValid) return fail('STEP_UP_REQUIRED', REQUEST_RESULT_MESSAGES.STEP_UP_REQUIRED ?? 'Enter your PIN.');
    const token = this.stepUp.token;
    const r = await this.ask('action.decide', { action_id: actionId, decision, payload_sha256: hash, step_up_token: token }, { silent: true });
    this.stepUp = null;
    return r;
  }

  async saveLayout(profile: LayoutProfile, slots: LayoutSlots): Promise<Outcome> {
    const r = await this.ask('layout.save', { profile, slots }, { silent: true });
    if (r.ok) this.layouts = { ...this.layouts, [profile]: slots };
    return r;
  }

  requestSync(): void {
    this.transport?.send('sync.request', {});
  }
}

/** A device's name for people: the name it was given, else its role. Plain text (events.v1 DeviceName). */
export function deviceLabel(d: Pick<DeviceEntry, 'device_name' | 'role'>): string {
  return d.device_name ? safeText(d.device_name, MAX_DEVICE_NAME) : d.role === 'kiosk' ? 'Kiosk display' : 'Unnamed device';
}

function fail(code: string, message: string): Outcome {
  return { ok: false, code, message };
}

function upsert<T>(list: T[], item: T, key: (t: T) => string): T[] {
  const k = key(item);
  const i = list.findIndex((x) => key(x) === k);
  if (i === -1) return [...list, item];
  const next = list.slice();
  next[i] = item;
  return next;
}
