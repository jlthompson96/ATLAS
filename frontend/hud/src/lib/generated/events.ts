// GENERATED FILE. Do not edit.
// Source: contracts/events.v1.schema.json (via `npm run gen:types`).
// A test and `npm run lint` fail if this file is stale.

export const SCHEMA_REVISION = "1.25.0" as const;

export const SERVER_TYPES = ["state.changed","audio.level","transcript.partial","transcript.final","assistant.delta","panel.update","host.status","task.progress","action.pending","action.resolved","alert","privacy.mode","clock.pong","sync.snapshot","stepup.granted","request.result","tts.audio","portfolio.preview","google.reauth.state","health.reauth.state","pairing.code","pairing.redeemed","devices.listed","task.trail","memory.exported","memory.listed","history.found","skill.listed","memory.review.listed","job.listed","job.notice","learning.timeline.listed","health.listed"] as const;
export type ServerType = (typeof SERVER_TYPES)[number];
export const CLIENT_TYPES = ["text.input","ptt.start","ptt.stop","action.decide","task.kill","killswitch.all","privacy.set","portfolio.unlock","layout.save","clock.ping","sync.request","stepup.verify","activity.ping","ptt.audio","portfolio.import","portfolio.import.decide","portfolio.alert_rule","google.reauth","health.reauth","markets.refresh","pairing.create","pairing.cancel","device.list","device.revoke","task.trail.get","memory.export","memory.list","memory.forget","memory.pin","memory.edit","memory.settings","memory.wipe","history.search","history.forget","history.wipe","skill.list","skill.approve","skill.edit","skill.reject","skill.disable","skill.delete","memory.review.list","memory.review.approve","memory.review.reject","job.list","job.approve","job.edit","job.pause","job.reject","job.delete","skill.restore","skill.duplicate.dismiss","learning.timeline","health.get","health.settings"] as const;
export type ClientType = (typeof CLIENT_TYPES)[number];

/** Fields that must never be logged (x-atlas-sensitive). */
export const SENSITIVE_KEYS: readonly string[] = ["assistant_text","csv","description","device_name","instruction","keywords","last_result","markdown","pairing_code","passphrase","pcm","pin","prompt","query","redirect_url","step_up_token","text","tickers","title","token","triggers","url","user_text"];

export const STATE_TRANSITIONS: Readonly<Record<string, readonly string[]>> = {
  "idle": [
    "listening",
    "thinking",
    "waking_host",
    "llm_unreachable"
  ],
  "listening": [
    "thinking",
    "waking_host",
    "idle",
    "llm_unreachable",
    "error"
  ],
  "thinking": [
    "speaking",
    "idle",
    "llm_unreachable",
    "error",
    "waking_host"
  ],
  "speaking": [
    "idle",
    "llm_unreachable",
    "listening",
    "error"
  ],
  "waking_host": [
    "waking_host",
    "thinking",
    "error"
  ],
  "error": [
    "idle",
    "llm_unreachable"
  ],
  "llm_unreachable": [
    "llm_unreachable",
    "idle",
    "listening",
    "thinking",
    "waking_host"
  ]
};

/** Milliseconds since the Unix epoch, server clock unless stated. */
export type EpochMs = number;

export type Id = string;

export type Sha256Hex = string;

/** Machine-readable reason, e.g. WAKE_FAILED. Catalogue: contracts/README.md. */
export type Code = string;

/** Money and prices are decimal strings, never JSON numbers (computed with Python Decimal on the Pi, §2.16). */
export type Decimal = string;

export type Pct = number;

export type SignedPct = number;

export type ShortText = string;

/** Derived from third-party content (email, Discord, calendar, web). The HUD MUST render it as plain text only: never as HTML or Markdown, never as a link target or image source. */
export type UntrustedText = string;

export type Date = string;

export type Symbol = string;

/** Orb state (§4.3). 'idle' and 'llm_unreachable' are the two resting states: the server returns to llm_unreachable instead of idle while the core is offline. */
export const StateValues = ["idle","listening","thinking","speaking","waking_host","error","llm_unreachable"] as const;
export type State = (typeof StateValues)[number];

/** Wake stages in order (§5.4). Within one waking_host episode the stage never goes backwards. */
export const WakeStageValues = ["packet","link","api","model"] as const;
export type WakeStage = (typeof WakeStageValues)[number];

export type StateChanged = {
  state: State;
  /** Short human text shown after the label, e.g. ERROR: <detail>. */
  detail?: string;
  code?: Code;
  wake?: WakeProgress;
};

export type WakeProgress = {
  stage: WakeStage;
  elapsed_ms: number;
  /** 60000 for interactive wakes, 120000 for unattended (§5.4, §5.5). */
  deadline_ms: number;
};

export type AudioLevel = {
  stream: "tts" | "mic";
  /** tts: server-clock epoch ms at which levels[0] becomes audible; batches are sent >= 100 ms ahead of t_play (§4.4). mic: server-clock capture time of levels[0]. */
  t_play: number;
  frame_ms: 16;
  levels: number[];
};

/** Since 1.4.0. What a portfolio.import would change, for confirmation (§2.16). Sent only to the device that sent the CSV, never while it is in privacy mode; never logged; not part of sync.snapshot. */
export type PortfolioPreview = {
  import_id: Id;
  /** 10 minutes after the preview was made; a later save gets UNKNOWN_IMPORT. */
  expires_at: EpochMs;
  export_date?: Date;
  accounts: number;
  positions: number;
  changes: ({
    /** Masked account number (…0001). */
    account: string;
    symbol: Symbol;
    /** Quantity now; null: not held. */
    before: Decimal | null;
    /** Quantity after saving; null: no longer held. */
    after: Decimal | null;
  })[];
  /** Positions whose quantity stays the same. */
  unchanged: number;
  /** Since 1.7.0. How many changes there are before the list was cut to 300; the HUD shows "and N more" when larger than the list. */
  changes_total?: number;
  /** Since 1.7.0. How many rows were skipped before the list was cut to 50. */
  skipped_total?: number;
  skipped: ({
    /** A symbol or "row N" from the file. */
    what: UntrustedText;
    why: ShortText;
  })[];
};

/** Spoken reply audio. Sent only to the device that started the voice turn, never while that device is in privacy mode (contracts/README.md, voice rules). */
export type TtsAudio = {
  /** The assistant utterance being spoken; matches its transcript.final. */
  utterance_id: Id;
  /** 0, 1, 2, ... within one utterance. */
  chunk: number;
  /** Server-clock epoch ms at which the first sample of this chunk becomes audible; the same clock as the audio.level tts batches (§4.4). */
  t_play: number;
  sample_rate: 16000 | 22050 | 24000;
  /** Base64 of mono signed 16-bit little-endian PCM, at most 65536 bytes decoded. Content: never logged or written to disk. */
  pcm: string;
  /** True on the last chunk of the utterance. */
  final: boolean;
};

export type SourceRef = {
  kind: "user" | "email" | "discord" | "calendar" | "web" | "memory" | "market" | "system";
  /** Resource ID, e.g. gmail:msg/18c2f..., web:src/42. */
  ref: string;
  label?: UntrustedText;
};

export type Provenance = {
  /** True when any input came from untrusted content. The HUD MUST show a visible provenance flag (§8.3). */
  tainted: boolean;
  sources: SourceRef[];
};

export type Transcript = {
  utterance_id: Id;
  role: "user" | "assistant";
  text: string;
  /** user: how the input arrived. assistant: whether the reply was spoken or text-only. */
  source: "voice" | "text";
  provenance?: Provenance;
};

export type AssistantDelta = {
  utterance_id: Id;
  text: string;
};

/** Panels fed by panel.update. Other panels are derived client-side: clock (synced server time), system and host (host.status), pending (action.*), research (task.progress), transcript (transcript.*, assistant.delta). */
export const DataPanelIdValues = ["weather","egress_audit","digest","email","discord","calendar","markets","portfolio"] as const;
export type DataPanelId = (typeof DataPanelIdValues)[number];

export const LayoutPanelIdValues = ["clock","weather","system","host","egress_audit","pending","research","digest","email","discord","calendar","markets","portfolio","transcript"] as const;
export type LayoutPanelId = (typeof LayoutPanelIdValues)[number];

export type PanelUpdate = {
  panel_id: DataPanelId;
  /** Fixed per panel (§4.6); enforced below. */
  sensitivity: "public" | "personal" | "secret";
  /** True when the server has applied privacy-mode redaction for this device; data then uses the panel's redacted shape. */
  redacted: boolean;
  updated_at: EpochMs;
  /** Present when the source is failing and data is the last good copy (e.g. FI-12). */
  stale_since?: EpochMs;
  data: Record<string, unknown>;
};

/** Panel is hidden in privacy mode. */
export type HiddenRedacted = Record<string, never>;

/** Count only in privacy mode. */
export type CountRedacted = {
  unread: number;
};

export type WeatherData = {
  location_label?: string;
  temp_c: number;
  feels_like_c?: number;
  /** WMO weather interpretation code, as returned by Open-Meteo. */
  condition_code: number;
  condition: string;
  high_c: number;
  low_c: number;
  precip_prob_pct?: Pct;
  wind_kph?: number;
  hourly?: ({
    t: EpochMs;
    temp_c: number;
    condition_code: number;
  })[];
  /** Required by Open-Meteo's licence (§2.15). The panel must display it. */
  attribution: "Weather data by Open-Meteo.com (CC BY 4.0)";
};

export type EgressAuditData = {
  egress: {
    proxy: "up" | "down";
    allowed_24h: number;
    blocked_24h: number;
  };
  audit: {
    /** PT-13: 'broken' must render as a clear failure (✗). */
    chain: "ok" | "broken" | "unverified";
    records_24h: number;
    last_verified_at?: EpochMs;
    last_checkpoint_at?: EpochMs;
  };
};

export type DigestData = {
  date: Date;
  items: ({
    kind: "research" | "wake_failure" | "market" | "alert" | "reauth" | "actions";
    title: string;
    level?: "info" | "warn" | "critical";
    ref?: Id;
  })[];
};

export type AuthStatus = {
  /** 'expiring' from 24 h before expiry (weekly re-authorization, §2.10). */
  status: "ok" | "expiring" | "expired" | "missing";
  expires_at?: EpochMs;
};

export type EmailData = {
  unread: number;
  auth: AuthStatus;
  items: ({
    id: Id;
    from_display: UntrustedText;
    from_domain: string;
    subject: UntrustedText;
    received_at: EpochMs;
    unread: boolean;
    flags?: ("new_sender" | "suspicious")[];
  })[];
};

export type DiscordData = {
  unread: number;
  items: ({
    id: Id;
    channel: UntrustedText;
    author_display: UntrustedText;
    excerpt?: UntrustedText;
    at: EpochMs;
  })[];
};

export type CalendarData = {
  auth: AuthStatus;
  events: ({
    id: Id;
    title: UntrustedText;
    start: EpochMs;
    end: EpochMs;
    all_day: boolean;
    location?: UntrustedText;
  })[];
};

/** Next event's time only in privacy mode (§4.6). */
export type CalendarRedacted = {
  next_event_start: EpochMs | null;
};

export type Quote = {
  symbol: Symbol;
  label?: string;
  /** Set when an ETF stands in for an index, e.g. 'S&P 500' for SPY (§2.16). The HUD labels it as a proxy. */
  proxy_for?: string;
  price: Decimal;
  change_pct: SignedPct;
  as_of: EpochMs;
  delayed: boolean;
  sparkline?: number[];
};

export type MarketsData = {
  session: "pre" | "open" | "after" | "closed" | "holiday";
  /** Indices and the user's display watchlist. Decoy tickers (D22) are never sent to the HUD. */
  quotes: Quote[];
  credits?: {
    used_today: number;
    limit_today: number;
  };
};

export type PortfolioData = {
  locked: true;
} | {
  locked: false;
  currency: "USD";
  total_value: Decimal;
  day_change: Decimal;
  day_change_pct: SignedPct;
  total_gain?: Decimal;
  total_gain_pct?: SignedPct;
  as_of: EpochMs;
  /** Date of the Fidelity export used to value mutual funds (§2.16). */
  nav_as_of?: Date;
  top_movers: ({
    symbol: Symbol;
    change_pct: SignedPct;
    value?: Decimal;
    weight_pct?: Pct;
  })[];
  alerts?: ({
    alert_id: Id;
    symbol: Symbol;
    message: string;
  })[];
  /** Since 1.5.0. Every position, one row per symbol across accounts, largest value first. Never sent to a kiosk device (atlas-ui removes it); absent in the redacted shape (privacy mode). */
  holdings?: ({
    /** Cash is one CASH row. */
    symbol: Symbol;
    kind: "equity" | "fund" | "cash";
    /** Shares; dollars for cash. */
    quantity: Decimal;
    price: Decimal;
    /** live: a market quote; export: the import's last price (funds' NAV, or before the first quote); cost: your average cost (a simple holdings list, before the first quote). */
    priced: "live" | "export" | "cost";
    value: Decimal;
    weight_pct: Pct;
    day_change: Decimal;
    day_change_pct: SignedPct;
    cost_basis?: Decimal;
    gain?: Decimal;
    gain_pct?: SignedPct;
  })[];
  /** Since 1.6.0. The total value at each trading day's close, oldest first (the latest 400). Never sent to a kiosk device (atlas-ui removes it); absent in the redacted shape (privacy mode). */
  history?: ({
    date: Date;
    value: Decimal;
    cost_basis?: Decimal;
  })[];
  /** Since 1.7.0. The alert rules kept in the encrypted portfolio file (§2.16), changed with portfolio.alert_rule. Never sent to a kiosk device (atlas-ui removes it); absent in the redacted shape (privacy mode). */
  alert_rules?: {
    /** The default rule for every stock and ETF held: a move of at least this % in a day. null: off. */
    move_pct: Decimal | null;
    rules: ({
      rule_id: AlertRuleId;
      symbol: Symbol;
      kind: AlertRuleKind;
      /** move: a percentage; above/below: a price. */
      value: Decimal;
    })[];
  };
};

export type PortfolioRedacted = {
  locked: true;
} | {
  locked: false;
  day_change_pct: SignedPct;
};

export type HostStatus = {
  pi: {
    cpu_pct: Pct;
    ram_pct: Pct;
    temp_c: number;
    /** Compared against the 100 MB/day microSD budget (§3.5). disk_write_window says what it covers. */
    disk_write_mb_24h: number;
    /** Since 1.11.0 (proposal 2026-12-04-disk-write-window). What disk_write_mb_24h covers. since_boot: up under a day, so every write since boot. last_24h: the change over the last 24 h. daily_average: atlas-core restarted within the last day on a machine up longer, so the average daily rate since boot. Absent: treat as last_24h. */
    disk_write_window?: "since_boot" | "last_24h" | "daily_average";
    throttled?: boolean;
  };
  llm: {
    power: "asleep" | "waking" | "up" | "unknown";
    /** WireGuard tunnel. */
    link: "up" | "down";
    /** LLM server availability (§5.6): degraded → HOST: DEGRADED; busy → HOST: BUSY (D16); signed_out → CORE OFFLINE · SIGNED OUT. */
    service: "ready" | "loading" | "degraded" | "busy" | "signed_out" | "down" | "unknown";
    gpu?: {
      util_pct: Pct;
      vram_used_mb: number;
      vram_total_mb: number;
      temp_c: number;
    };
    model_loaded?: string;
  };
  voice: {
    /** unavailable → VOICE UNAVAILABLE · TYPE BELOW (§5.6, FI-4). */
    status: "ok" | "unavailable";
    /** suppressed while ATLAS speaks unless AEC is verified (§2.2). */
    wake_word: "active" | "suppressed" | "off";
  };
};

export type Budget = {
  steps: number;
  time_s: number;
  tokens: number;
  bytes: number;
};

export type TaskProgress = {
  task_id: Id;
  kind: "research";
  status: "queued" | "running" | "blocked" | "done" | "failed" | "killed";
  /** The user's research question, shortened. Omitted when redacted. */
  title?: string;
  redacted: boolean;
  step: number;
  /** Limits (§2.13). */
  budget: Budget;
  /** Consumed so far. */
  used: Budget;
  unattended: boolean;
  flags?: ("low_source_coverage" | "paused_window_end" | "citation_failures")[];
  result_ref?: Id;
};

export const ActionKindValues = ["email.send","discord.post","research.schedule","portfolio.import"] as const;
export type ActionKind = (typeof ActionKindValues)[number];

export type ActionPending = {
  action_id: Id;
  kind: ActionKind;
  summary: ShortText;
  /** The exact payload the executor will run, serialized with RFC 8785 (JCS). payload_sha256 = SHA-256 of its UTF-8 bytes. The HUD MUST recompute the hash and refuse to offer Approve on mismatch, and displays the payload parsed from this string. Kind-specific payload shapes are added in later minor revisions. */
  payload_canonical: string;
  payload_sha256: Sha256Hex;
  provenance: Provenance;
  warnings?: ("new_recipient" | "not_on_allowlist" | "tainted_args" | "unattended_origin")[];
  created_at: EpochMs;
  expires_at: EpochMs;
  redacted: false;
} | {
  action_id: Id;
  expires_at: EpochMs;
  redacted: true;
};

/** Removes the item from the pending list (approved items stay visible until executed or failed). */
export type ActionResolved = {
  action_id: Id;
  outcome: "approved" | "denied" | "expired" | "executed" | "failed" | "withdrawn";
  code?: Code;
  at: EpochMs;
};

export type Alert = {
  alert_id: Id;
  level: "info" | "warn" | "critical";
  code: Code;
  message: ShortText;
};

/** Per device. While on, the server redacts personal/secret data for this device and stops sending transcript.* and assistant.delta. On every change the server follows with a fresh sync.snapshot. reason=inactivity: the device sent no interaction for its inactivity window; every client frame except clock.ping and sync.request counts as interaction, including activity.ping. */
export type PrivacyMode = {
  on: boolean;
  reason: "user" | "inactivity";
};

export type ClockPong = {
  client_t: number;
  server_t: EpochMs;
};

export type Device = {
  device_id: Id;
  role: "kiosk" | "remote";
  /** False for the kiosk by default (AP-4). */
  can_approve: boolean;
  /** False for a kiosk. Only a remote device may unlock or change the portfolio (FORBIDDEN_DEVICE otherwise). There is no settings exception. */
  can_unlock_portfolio: boolean;
  /** Whether this device may use push-to-talk (ADR 0003). Absent: the server didn't say (before 1.3.0). */
  can_talk?: boolean;
};

export type LayoutSlots = {
  top?: LayoutPanelId;
  left: LayoutPanelId[];
  right: LayoutPanelId[];
  bottom?: LayoutPanelId;
};

export const LayoutProfileValues = ["kiosk","remote","compact"] as const;
export type LayoutProfile = (typeof LayoutProfileValues)[number];

export type SyncSnapshot = {
  server: {
    version: string;
    schema_revision: string;
    boot_id: Id;
  };
  device: Device;
  state: StateChanged;
  host: HostStatus;
  privacy: PrivacyMode;
  panels: PanelUpdate[];
  actions: ActionPending[];
  tasks: TaskProgress[];
  /** The most recent alerts, oldest first. */
  alerts: Alert[];
  /** Most recent final utterances, oldest first. Empty while privacy mode is on. */
  transcript: Transcript[];
  layouts: {
    kiosk?: LayoutSlots;
    remote?: LayoutSlots;
    compact?: LayoutSlots;
  };
};

export type StepupGranted = {
  token: string;
  /** 60 s after the PIN was verified (§4.5). */
  expires_at: EpochMs;
};

export type RequestResult = {
  /** seq of the client frame this answers. */
  ref_seq: number;
  ok: boolean;
  code?: Code;
  message?: ShortText;
};

/** Units the asking device reads, from the HUD's temperature setting: metric = °C and km/h, imperial = °F and mph. Absent means metric. Tools give measurements in this unit so the model never converts (contracts/README.md, reply units; since 1.17.0). */
export const ReplyUnitsValues = ["metric","imperial"] as const;
export type ReplyUnits = (typeof ReplyUnitsValues)[number];

/** Start a tap-to-talk recording. Empty, or with the units the reply should use (since 1.17.0). */
export type PttStart = {
  units?: ReplyUnits;
};

export type Empty = Record<string, never>;

export type PttStop = {
  /** True: throw the recording away instead of transcribing it. Absent or false: transcribe it. */
  cancel?: boolean;
};

/** Microphone audio, only between an accepted ptt.start and its ptt.stop. No reply when accepted; a refused chunk gets one request.result and ends the recording (contracts/README.md, voice rules). */
export type PttAudio = {
  /** 0, 1, 2, ... within one recording, increasing by 1. */
  chunk: number;
  /** Base64 of 16 kHz mono signed 16-bit little-endian PCM, at most 8192 bytes (256 ms) decoded. Content: never logged or written to disk. */
  pcm: string;
};

export type TextInput = {
  /** What the user typed. Content: never logged (redact_for_log; contracts/README.md, free-text client strings). */
  text: string;
  units?: ReplyUnits;
};

export type ActionDecide = {
  action_id: Id;
  decision: "approve" | "deny";
  /** The hash the HUD itself computed from payload_canonical. */
  payload_sha256: Sha256Hex;
  step_up_token: string;
};

export type TaskKill = {
  task_id: Id;
};

export type PrivacySet = {
  on: boolean;
  /** Required to turn privacy mode off from a remote device (§4.6). */
  step_up_token?: string;
};

/** Never logged, never sent to an LLM, rate-limited. A kiosk is FORBIDDEN_DEVICE: only a remote device may unlock the portfolio. There is no settings exception. */
export type PortfolioUnlock = {
  passphrase: string;
};

/** Since 1.4.0. Only from a device with can_unlock_portfolio, not in privacy mode, while the portfolio is unlocked. Answered by request.result; when ok, a portfolio.preview follows to this device only. At most 10 in 10 minutes (RATE_LIMITED). */
export type PortfolioImport = {
  /** The Fidelity Positions export's text, read in the browser. Goes from atlas-ui straight to atlas-market (market.sock), never through atlas-core; held in memory only, never logged or written anywhere but the encrypted portfolio file (§2.16). */
  csv: string;
};

export type AlertRuleId = string;

/** move: the symbol moves at least value % in a day, either way; above/below: its price reaches value. */
export const AlertRuleKindValues = ["move","above","below"] as const;
export type AlertRuleKind = (typeof AlertRuleKindValues)[number];

/** Since 1.7.0. One change to the alert rules. Only from a device with can_unlock_portfolio, not in privacy mode, while the portfolio is unlocked; no step-up. Goes from atlas-ui to atlas-market only. Answered by request.result (codes RULE_INVALID, UNKNOWN_RULE, FORBIDDEN_DEVICE, PRIVACY_MODE, PORTFOLIO_LOCKED, RATE_LIMITED, NOT_AVAILABLE); after ok the Portfolio panel republishes. At most 30 in 10 minutes. */
export type PortfolioAlertRule = {
  change: "add";
  symbol: Symbol;
  kind: AlertRuleKind;
  /** move: 0 < value <= 100 (%); above/below: 0 < value < 10^9. Checked by atlas-market (RULE_INVALID). */
  value: Decimal;
} | {
  change: "remove";
  rule_id: AlertRuleId;
} | {
  change: "default";
  /** 0 < value <= 100; null turns the default off. */
  move_pct: Decimal | null;
};

/** Since 1.8.0. Reconnect Google (the weekly re-authorization of the read grant, PLAN §2.10; proposal 2026-11-30-google-reauth). Only from a device with can_approve (FORBIDDEN_DEVICE). Goes from atlas-ui to atlas-google (google.sock) only, never through atlas-core. Answered by request.result (codes REAUTH_INVALID, UNKNOWN_FLOW, GOOGLE_REFUSED, ACCOUNT_CHANGED, EXPIRED, FORBIDDEN_DEVICE, STEP_UP_REQUIRED, RATE_LIMITED, NOT_AVAILABLE). start: a google.reauth.state {state: consent} follows to this device only; at most 5 in 10 minutes per device. finish: the address the browser landed on after consent (http://127.0.0.1:<port>/?state=...&code=...), with a step-up token. cancel: drops the flow. */
export type GoogleReauth = {
  step: "start";
} | {
  step: "finish";
  flow_id: Id;
  /** Carries a one-time authorization code bound to atlas-google's PKCE verifier. Held in memory only, never logged. */
  redirect_url: string;
  step_up_token: string;
} | {
  step: "cancel";
  flow_id: Id;
};

/** Since 1.8.0. A Google reconnect flow's progress, to the device that started it only; never in sync.snapshot. consent: open consent_url (only if it matches the pattern; built by atlas-google, never from third-party text) and finish by expires_at (10 minutes). done: the new grant expires at expires_at; the Email and Calendar panels republish. failed: the flow ended with code (for a finish that had no request to answer, e.g. the browser on the same machine). */
export type GoogleReauthState = {
  flow_id: Id;
  state: "consent";
  consent_url: string;
  expires_at: EpochMs;
} | {
  flow_id: Id;
  state: "done";
  expires_at: EpochMs;
} | {
  flow_id: Id;
  state: "failed";
  code: Code;
};

/** Since 1.13.0. Reconnect Withings or Oura (proposal 2026-12-08-hevy-and-health-reauth). Only from a device with can_approve (FORBIDDEN_DEVICE). Goes from atlas-ui to atlas-health (health.sock) only, never through atlas-core. Answered by request.result (codes REAUTH_INVALID, UNKNOWN_FLOW, UNKNOWN_VENDOR, EXPIRED, FORBIDDEN_DEVICE, STEP_UP_REQUIRED, RATE_LIMITED, NOT_AVAILABLE). start: a health.reauth.state {state: consent} follows to this device only; at most 5 in 10 minutes per device. finish: the address the browser landed on after consent, with a step-up token. cancel: drops the flow. Hevy uses an API key, not this message. */
export type HealthReauth = {
  step: "start";
  vendor: "withings" | "oura";
} | {
  step: "finish";
  vendor: "withings" | "oura";
  flow_id: Id;
  /** Carries a one-time authorization code. Held in memory only, never logged. */
  redirect_url: string;
  step_up_token: string;
} | {
  step: "cancel";
  vendor: "withings" | "oura";
  flow_id: Id;
};

/** Since 1.13.0. A Withings/Oura reconnect flow's progress, to the device that started it only; never in sync.snapshot. consent: open consent_url only if it matches the vendor pattern (built by atlas-health). done / failed as for Google. */
export type HealthReauthState = {
  flow_id: Id;
  vendor: "withings" | "oura";
  state: "consent";
  consent_url: string;
  expires_at: EpochMs;
} | {
  flow_id: Id;
  vendor: "withings" | "oura";
  state: "done";
  expires_at: EpochMs;
} | {
  flow_id: Id;
  vendor: "withings" | "oura";
  state: "failed";
  code: Code;
};

/** Since 1.4.0. Save replaces the holdings (alert rules kept) and the Portfolio panel updates as usual; codes UNKNOWN_IMPORT, STEP_UP_REQUIRED, PRIVACY_MODE, PORTFOLIO_LOCKED. */
export type PortfolioImportDecide = {
  import_id: Id;
  decision: "save" | "discard";
  /** Required for save (STEP_UP_REQUIRED otherwise); not needed to discard. */
  step_up_token?: string;
};

export type LayoutSave = {
  profile: LayoutProfile;
  slots: LayoutSlots;
};

export type ClockPing = {
  client_t: number;
};

export type SyncRequest = {
  last_seq?: number;
};

export type StepupVerify = {
  pin: string;
};

export const DeviceRoleValues = ["kiosk","remote"] as const;
export type DeviceRole = (typeof DeviceRoleValues)[number];

/** Since 1.10.0. A name the owner gave a device when making its pairing code (e.g. 'iPad'). Free text: never logged; the HUD renders it as plain text only. */
export type DeviceName = string;

/** Since 1.10.0 (proposal 2026-12-04-hud-pair-and-devices). A one-time pairing code made by pairing.create, to the asking device only; never in sync.snapshot, withheld in privacy mode. Type it into /pair on the new device. Single use; atlas-ui stores only its hash. */
export type PairingCode = {
  code_id: Id;
  pairing_code: string;
  role: DeviceRole;
  device_name?: DeviceName;
  /** 10 minutes after it was made. */
  expires_at: EpochMs;
};

export type DeviceEntry = {
  device_id: Id;
  role: DeviceRole;
  device_name?: DeviceName;
  paired_at: EpochMs;
  /** Has an open /ws/events connection now. */
  online: boolean;
  /** The device this message is sent to. */
  this_device: boolean;
};

/** Since 1.10.0. A code this device made was just used: device is the newly paired one. To every connection of the device that made the code; withheld in privacy mode. */
export type PairingRedeemed = {
  code_id: Id;
  device: DeviceEntry;
};

/** Since 1.10.0. Every paired (not revoked) device. Answers device.list and follows an ok device.revoke; to the asking device only; never in sync.snapshot; withheld in privacy mode. */
export type DevicesListed = {
  devices: DeviceEntry[];
};

/** Since 1.10.0. Make a one-time pairing code for a new device. Only from a device with can_approve (FORBIDDEN_DEVICE), not in privacy mode (PRIVACY_MODE), with a step-up token (STEP_UP_REQUIRED). At most 3 in 10 minutes per device, or 8 unused codes waiting (RATE_LIMITED); 32 devices already paired: DEVICE_LIMIT. On ok a pairing.code follows, to this device only. */
export type PairingCreate = {
  role: DeviceRole;
  device_name?: DeviceName;
  step_up_token: string;
};

/** Since 1.10.0. Stop a code this device made from working. Only from a device with can_approve; allowed in privacy mode; no step-up. A code that was used, expired, cancelled, or made by another device: EXPIRED. */
export type PairingCancel = {
  code_id: Id;
};

/** Since 1.10.0. Unpair a device; its connections close at once. Only from a device with can_approve, with a step-up token (STEP_UP_REQUIRED); allowed in privacy mode. Not the sending device itself (FORBIDDEN_DEVICE). Not paired: UNKNOWN_DEVICE. On ok a devices.listed follows, to this device only. */
export type DeviceRevoke = {
  device_id: Id;
  step_up_token: string;
};

/** Since 1.12.0 (proposal 2026-12-07-research-trail). Ask for a research task's trail. Only from a remote device (FORBIDDEN_DEVICE on the kiosk), not in privacy mode (PRIVACY_MODE). Unknown or expired task: UNKNOWN_TASK. At most 60 a minute per device (RATE_LIMITED). On ok a task.trail follows, to this device only. */
export type TaskTrailGet = {
  task_id: Id;
};

/** Since 1.12.0. What a research task did, step by step, oldest first. Answers task.trail.get; to the asking device only; never in sync.snapshot; withheld in privacy mode. */
export type TaskTrail = {
  task_id: Id;
  entries: TrailEntry[];
  /** More than 200 entries were recorded: the first 199 and the last are kept. */
  truncated: boolean;
};

/** Since 1.12.0. One step of a research task. Never page text, quotes or model output: only the query, public page addresses, counts, codes and timings. */
export type TrailEntry = {
  at: EpochMs;
  /** The same count as task.progress.step. */
  step: number;
  kind: "queued" | "started" | "search" | "fetch" | "skip" | "checked" | "summarized" | "finished";
  /** search: the query sent to the search engine. */
  query?: string;
  /** search: how many results came back. */
  hits?: number;
  /** fetch, skip: scheme, host and path only; the query string and fragment are dropped. */
  url?: string;
  /** fetch: the source this page became. */
  source_id?: string;
  /** fetch: the page's size. */
  bytes?: number;
  /** search, fetch, skip, summarized: how long the step took. */
  ms?: number;
  /** skip: why: REFUSED (with http_status), UNREADABLE, EMPTY_TEXT, or the research gateway's refusal code (REDIRECT, FETCH_FAILED, BUDGET_PAGES, BUDGET_BYTES, BUDGET_TIME, DENYLIST, DNS_FAILED, PRIVATE_HOST, …). search: the gateway's code when it failed. finished: DONE, FAILED, KILLED, KILL_SWITCH, NO_SOURCES. */
  code?: Code;
  /** skip: the page's HTTP status when it answered with an error. */
  http_status?: number;
  /** checked, summarized, finished. */
  counts?: {
    claims?: number;
    verified?: number;
    sources?: number;
    statements?: number;
    linked?: number;
  };
  /** started. */
  unattended?: boolean;
  /** summarized: the model gave no usable summary and the short fallback was used. */
  fallback?: boolean;
};

/** Since 1.14.0 (proposal 2026-12-10-memory-export). Ask for a markdown copy of non-expired memories. Only from a remote device (FORBIDDEN_DEVICE on the kiosk), not in privacy mode (PRIVACY_MODE), with a step-up token spent once (STEP_UP_REQUIRED). format is markdown. On ok, memory.exported follows to this device only. The text is never logged and is not part of sync.snapshot. */
export type MemoryExport = {
  format: "markdown";
  step_up_token: string;
};

/** Since 1.14.0. The markdown export. Answers memory.export; to the asking device only; never in sync.snapshot; withheld in privacy mode. markdown is the whole file (sensitive: it is the memories). filename is the download name. count is how many non-expired rows are in the file. truncated is true when the file was cut so the frame stays under the WebSocket limit. */
export type MemoryExported = {
  format: "markdown";
  markdown: string;
  filename: "atlas-memories.md";
  count: number;
  truncated: boolean;
};

/** Since 1.15.0. A memory row, named as the audit log already names it (memory:row/17). */
export type MemoryId = string;

/** Since 1.15.0 (proposal 2026-12-10-memory-tab). Forget one row, trusted or not. Remote device only (FORBIDDEN_DEVICE on the kiosk). Allowed in privacy mode: it only deletes. No PIN. A row that does not exist or has expired: UNKNOWN_MEMORY. */
export type MemoryForget = {
  id: MemoryId;
};

/** Since 1.15.0. Pin a trusted row (kept until deleted) or unpin it (it expires extracted_retention_days from now). The flag and the expiry change together. An untrusted row or an episode note: INVALID_MESSAGE. Remote device only; refused in privacy mode (PRIVACY_MODE); UNKNOWN_MEMORY. */
export type MemoryPin = {
  id: MemoryId;
  pinned: boolean;
};

/** Since 1.15.0. Replace a trusted row's text with the owner's. It stays trusted, its provenance is this edit, and a pinned row stays pinned. Whitespace is collapsed; text with '$', or nothing left after cleaning: INVALID_MESSAGE. An untrusted row or an episode note: INVALID_MESSAGE. Remote device only; refused in privacy mode; UNKNOWN_MEMORY. text is sensitive. */
export type MemoryEdit = {
  id: MemoryId;
  text: string;
};

/** Since 1.15.0. Change memory settings (atlas-core keeps them in memory-settings.json). Only the fields sent change. Remote device only. Allowed in privacy mode: it shows no rows. Answered by request.result; the current settings come with memory.listed. */
export type MemorySettingsSet = {
  /** Put trusted rows on each planner turn. Off keeps the rows. */
  inject?: boolean;
  /** Learn facts from the owner's own words. */
  auto_extract?: boolean;
  /** How long a learned (unpinned) row lives. Applies to rows learned or unpinned from now on. */
  extracted_retention_days?: 7 | 30 | 90 | 365;
  /** Since 1.16.0. After a quiet stretch, write a short note of what the owner said (his own lines only; never while the desktop is asleep). Off by default. */
  episodes?: boolean;
  /** Since 1.16.0. How long an episode note lives. Applies to notes written from now on. */
  episode_retention_days?: 7 | 30 | 90;
  /** Since 1.18.0. How long a conversation turn lives. Applies to turns recorded from now on. */
  history_retention_days?: 7 | 30 | 90 | 365;
  /** Since 1.20.0. review: extracted facts wait for approval. save: write them at once. */
  auto_extract_mode?: "review" | "save";
  /** Since 1.20.0. After a quiet stretch, propose memory changes from the owner's own history lines. */
  review_enabled?: boolean;
  /** Since 1.20.0. Hours with no turn before a review may run. */
  review_quiet_hours?: 1 | 2 | 4 | 8;
  /** Since 1.20.0. How long a pending proposal lives. */
  pending_retention_days?: 7 | 30 | 90;
  /** Since 1.22.0. Days without use before an active skill is marked stale. */
  skill_stale_days?: 7 | 14 | 30 | 60 | 90;
  /** Since 1.22.0. Days without use before a skill is archived. Never deleted by the curator. */
  skill_archive_days?: 30 | 60 | 90 | 180;
  /** Since 1.23.0. approve: Discord replies wait for HUD Approve + PIN. auto_safe: reply to the owner DM only when the reply has no sensitive data. */
  discord_reply_mode?: "approve" | "auto_safe";
};

/** Since 1.15.0. The memory settings as atlas-core holds them. episodes and episode_retention_days since 1.16.0. history_retention_days since 1.18.0. auto_extract_mode, review_enabled, review_quiet_hours and pending_retention_days since 1.20.0. skill_stale_days and skill_archive_days since 1.22.0. discord_reply_mode since 1.23.0. */
export type MemorySettings = {
  inject: boolean;
  auto_extract: boolean;
  extracted_retention_days: 7 | 30 | 90 | 365;
  episodes: boolean;
  episode_retention_days: 7 | 30 | 90;
  history_retention_days: 7 | 30 | 90 | 365;
  auto_extract_mode: "review" | "save";
  review_enabled: boolean;
  review_quiet_hours: 1 | 2 | 4 | 8;
  pending_retention_days: 7 | 30 | 90;
  skill_stale_days: 7 | 14 | 30 | 60 | 90;
  skill_archive_days: 30 | 60 | 90 | 180;
  discord_reply_mode: "approve" | "auto_safe";
};

/** Since 1.15.0. Delete every row. Remote device only; allowed in privacy mode; a step-up token spent once (STEP_UP_REQUIRED). atlas-core logs the count only. Backups keep deleted rows for their retention window (PLAN §2.7). */
export type MemoryWipe = {
  step_up_token: string;
};

/** Since 1.15.0. One stored row for the Memory tab. category since 1.16.0. */
export type MemoryRow = {
  id: MemoryId;
  /** Rendered as plain text: no Markdown, no links. A tainted row's text came from untrusted content and is shown as such. */
  text: string;
  pinned: boolean;
  /** Written from untrusted content. Can be forgotten, not pinned or edited. */
  tainted: boolean;
  /** Unix ms of the write or the last edit. */
  created_at: number;
  /** Since 1.16.0. fact: something the owner said, or text stored from outside (see tainted). episode: a note ATLAS wrote from the owner's own lines over a quiet stretch; never tainted, never pinned, never shown to the planner, and it can only be forgotten. */
  category: "fact" | "episode";
  /** Unix ms. Absent when the row is kept until deleted. */
  expires_at?: number;
};

/** Since 1.15.0. Answers memory.list (remote device only, not in privacy mode, at most 30 a minute). Non-expired rows, pinned first then newest, at most 200; truncated when more were left out. To the asking device only; never in sync.snapshot; withheld in privacy mode. */
export type MemoryListed = {
  rows: MemoryRow[];
  settings: MemorySettings;
  truncated: boolean;
};

/** Since 1.18.0. One stored conversation turn. */
export type HistoryId = string;

/** Since 1.18.0 (proposal 2026-12-29-history). Search or list conversation history. Empty or absent query lists recent turns. Remote device only (FORBIDDEN_DEVICE on the kiosk). Refused in privacy mode (PRIVACY_MODE). At most 30 a minute (RATE_LIMITED). query is sensitive. */
export type HistorySearch = {
  query?: string;
};

/** Since 1.18.0. Forget one turn. Remote device only. Allowed in privacy mode: it only deletes. No PIN. UNKNOWN_HISTORY if the turn does not exist or has expired. */
export type HistoryForget = {
  id: HistoryId;
};

/** Since 1.18.0. Delete every stored turn. Remote device only; allowed in privacy mode; a step-up token spent once (STEP_UP_REQUIRED). atlas-core logs the count only. */
export type HistoryWipe = {
  step_up_token: string;
};

/** Since 1.18.0. One stored turn for the Memory tab. Text is plain text, never Markdown or links. */
export type HistoryTurn = {
  id: HistoryId;
  user_text: string;
  assistant_text: string;
  /** The reply quoted untrusted content. The HUD shows it as such. */
  tainted: boolean;
  created_at: number;
  expires_at: number;
};

/** Since 1.18.0. Answers history.search. Newest first, at most 50; truncated when more were left out. To the asking device only; never in sync.snapshot; withheld in privacy mode. */
export type HistoryFound = {
  turns: HistoryTurn[];
  truncated: boolean;
};

/** Since 1.19.0. One stored skill. */
export type SkillId = string;

export type SkillStep = {
  tool: string;
  instruction: string;
};

export type SkillParam = {
  name: string;
  description: string;
};

/** Since 1.19.0. One skill for the Skills tab. Text is plain text, never Markdown or links. */
export type Skill = {
  id: SkillId;
  name: string;
  description: string;
  triggers: string[];
  keywords: string[];
  steps: SkillStep[];
  parameters: SkillParam[];
  status: "draft" | "active" | "stale" | "disabled" | "archived";
  usage_count: number;
  last_used_at?: number;
  created_at: number;
  updated_at: number;
};

/** Since 1.19.0. Approve a draft so it becomes active. Remote device only; refused in privacy mode; PIN spent once. */
export type SkillApprove = {
  id: SkillId;
  step_up_token: string;
};

/** Since 1.19.0. Edit a skill. At least one field besides id and the token. Remote device only; refused in privacy mode; PIN spent once. Free text is sensitive. */
export type SkillEdit = {
  id: SkillId;
  step_up_token: string;
  name?: string;
  description?: string;
  triggers?: string[];
  keywords?: string[];
  steps?: SkillStep[];
  parameters?: SkillParam[];
};

/** Since 1.19.0. Reject and delete a draft. Remote device only. Allowed in privacy mode. No PIN. */
export type SkillReject = {
  id: SkillId;
};

/** Since 1.19.0. Disable an active or stale skill, or enable a disabled one. Drafts and archived skills are INVALID_MESSAGE. Remote device only. Allowed in privacy mode. No PIN. */
export type SkillDisable = {
  id: SkillId;
  disabled: boolean;
};

/** Since 1.19.0. Delete a skill. Remote device only; allowed in privacy mode; PIN spent once. */
export type SkillDelete = {
  id: SkillId;
  step_up_token: string;
};

/** Since 1.19.0. Answers skill.list. Drafts first, then active, stale, disabled, archived, at most 80. duplicates since 1.22.0. To the asking device only; never in sync.snapshot; withheld in privacy mode. */
export type SkillListed = {
  skills: Skill[];
  pending_count: number;
  truncated: boolean;
  duplicates: SkillDuplicate[];
};

/** Since 1.22.0. Restore an archived skill to active. Remote device only. Allowed in privacy mode. No PIN. */
export type SkillRestore = {
  id: SkillId;
};

/** Since 1.22.0. One duplicate-skill suggestion. */
export type SkillDuplicateId = string;

/** Since 1.22.0. Two skills that look like duplicates. A suggestion only; nothing is merged. */
export type SkillDuplicate = {
  id: SkillDuplicateId;
  left_id: SkillId;
  right_id: SkillId;
  left_name: string;
  right_name: string;
  created_at: number;
};

/** Since 1.22.0. Dismiss a duplicate suggestion. Remote device only. Allowed in privacy mode. No PIN. */
export type SkillDuplicateDismiss = {
  id: SkillDuplicateId;
};

/** Since 1.22.0. List learning events. Optional kind filters to memory or skill. Remote device only. Allowed in privacy mode: the reply then omits text. */
export type LearningTimeline = {
  kind?: "memory" | "skill";
};

/** Since 1.22.0. One learning-timeline event. text is omitted in privacy mode. */
export type LearningEvent = {
  id: string;
  at: number;
  kind: "memory" | "skill";
  action: "learned" | "approved" | "edited" | "expired" | "archived" | "rejected" | "forgotten" | "stale" | "restored" | "drafted";
  resource_id: string;
  text?: string;
};

/** Since 1.22.0. Answers learning.timeline. Newest first, at most 100. To the asking device only; never in sync.snapshot. In privacy mode, events keep structure and omit text. */
export type LearningTimelineListed = {
  events: LearningEvent[];
  truncated: boolean;
};

/** Since 1.20.0. One pending memory proposal. */
export type MemoryPendingId = string;

/** Since 1.20.0. Approve a pending memory proposal. Optional text replaces the proposed text (edit-then-approve). Remote device only; refused in privacy mode; PIN spent once. text is sensitive. */
export type MemoryReviewApprove = {
  id: MemoryPendingId;
  step_up_token: string;
  text?: string;
};

/** Since 1.20.0. Reject and delete a pending proposal. Remote device only. Allowed in privacy mode. No PIN. */
export type MemoryReviewReject = {
  id: MemoryPendingId;
};

/** Since 1.20.0. One pending memory proposal. Text is plain text, never Markdown or links. Not a stored fact: the planner never sees it. */
export type MemoryPending = {
  id: MemoryPendingId;
  kind: "add" | "edit" | "merge" | "expire";
  text: string;
  origin: "extract" | "review";
  target_id?: MemoryId;
  merge_id?: MemoryId;
  created_at: number;
  expires_at: number;
};

/** Since 1.20.0. Answers memory.review.list. Newest first, at most 50. To the asking device only; never in sync.snapshot; withheld in privacy mode. */
export type MemoryReviewListed = {
  items: MemoryPending[];
  pending_count: number;
  truncated: boolean;
};

/** Since 1.21.0. One stored job. */
export type JobId = string;

/** Since 1.21.0. One job for the Jobs tab. Text is plain text, never Markdown or links. */
export type Job = {
  id: JobId;
  kind: "reminder" | "briefing" | "news";
  /** Since 1.25.0. Present when kind is news. */
  tickers?: string[];
  title: string;
  prompt: string;
  recurrence: "once" | "daily" | "weekdays" | "weekly";
  hour: number;
  minute: number;
  weekday?: number;
  next_run_at: number;
  status: "pending" | "active" | "paused" | "done";
  needs_model: boolean;
  skill_id?: SkillId;
  last_run_at?: number;
  last_status?: string;
  last_result?: string;
  created_at: number;
  updated_at: number;
};

/** Since 1.21.0. Approve a pending job so it becomes active. Remote device only; refused in privacy mode; PIN spent once. */
export type JobApprove = {
  id: JobId;
  step_up_token: string;
};

/** Since 1.21.0. Edit a job. At least one field besides id and the token. Remote device only; refused in privacy mode; PIN spent once. Free text is sensitive. */
export type JobEdit = {
  id: JobId;
  step_up_token: string;
  title?: string;
  prompt?: string;
  hour?: number;
  minute?: number;
  skill_id?: SkillId;
};

/** Since 1.21.0. Pause an active job, or resume a paused one. Remote device only. Allowed in privacy mode. No PIN. */
export type JobPause = {
  id: JobId;
  paused: boolean;
};

/** Since 1.21.0. Reject and delete a pending job. Remote device only. Allowed in privacy mode. No PIN. */
export type JobReject = {
  id: JobId;
};

/** Since 1.21.0. Delete a job. Remote device only; allowed in privacy mode; PIN spent once. */
export type JobDelete = {
  id: JobId;
  step_up_token: string;
};

/** Since 1.21.0. Answers job.list. Pending first, then active, paused, done, at most 30. To the asking device only; never in sync.snapshot; withheld in privacy mode. */
export type JobListed = {
  jobs: Job[];
  pending_count: number;
  truncated: boolean;
};

/** Since 1.21.0. A job result for the HUD. Withheld in privacy mode. text is sensitive. */
export type JobNotice = {
  job_id: JobId;
  kind: "reminder" | "briefing" | "news" | "failed" | "missed";
  level: "info" | "warn";
  text: string;
};

/** Since 1.24.0 (proposal 2026-12-30-system-health). Turn Discord health alerts on or off. Remote device only (FORBIDDEN_DEVICE on the kiosk). Allowed in privacy mode. A step-up token spent once (STEP_UP_REQUIRED). */
export type HealthSettingsSet = {
  alerts_enabled: boolean;
  step_up_token: string;
};

/** Since 1.24.0. One health incident. message is omitted on the kiosk. Never conversation content. */
export type HealthIncident = {
  id: string;
  kind: "hostd_unreachable" | "wireguard_down" | "llm_failing" | "job_given_up" | "disk_low" | "pi_overheat";
  level: "warn" | "bad";
  started_at: EpochMs;
  recovered_at?: EpochMs;
  message?: string;
};

/** Since 1.24.0. Answers health.get. To the asking device only; never in sync.snapshot. Allowed in privacy mode. The kiosk receives reduced: true (no store sizes, job ids, Discord details, incident messages, or settings). */
export type HealthListed = {
  overall: "ok" | "warn" | "bad";
  reduced: boolean;
  collected_at: EpochMs;
  pi: {
    uptime_s?: number;
    cpu_pct: Pct;
    ram_pct: Pct;
    temp_c?: number;
    throttled?: boolean;
    disk_free_mb?: number;
    disk_total_mb?: number;
    stores?: ({
      name: string;
      bytes: number;
    })[];
  };
  desktop: {
    power: "asleep" | "waking" | "up" | "unknown";
    hostd: "reachable" | "unreachable" | "unknown";
    expected_up: boolean;
  };
  tunnel: {
    interface: "up" | "down" | "unknown";
    last_handshake_at?: EpochMs;
    last_contact_at?: EpochMs;
  };
  llm: {
    service: "ready" | "loading" | "degraded" | "busy" | "signed_out" | "down" | "unknown";
    model_loaded?: string;
    latency_p50_ms?: number;
    latency_p95_ms?: number;
    latency_samples: number;
  };
  jobs: {
    failed_count: number;
    given_up_count: number;
    recent?: ({
      id: string;
      last_status: string;
      last_run_at?: EpochMs;
    })[];
  };
  discord: {
    configured: boolean;
    owner_channel?: boolean;
    last_ok?: boolean;
  };
  incidents: HealthIncident[];
  settings?: {
    alerts_enabled: boolean;
    discord_configured: boolean;
  };
};

/** Payload type of each server -> client event. */
export interface ServerPayloads {
  "state.changed": StateChanged;
  "audio.level": AudioLevel;
  "transcript.partial": Transcript;
  "transcript.final": Transcript;
  "assistant.delta": AssistantDelta;
  "panel.update": PanelUpdate;
  "host.status": HostStatus;
  "task.progress": TaskProgress;
  "action.pending": ActionPending;
  "action.resolved": ActionResolved;
  "alert": Alert;
  "privacy.mode": PrivacyMode;
  "clock.pong": ClockPong;
  "sync.snapshot": SyncSnapshot;
  "stepup.granted": StepupGranted;
  "request.result": RequestResult;
  "tts.audio": TtsAudio;
  "portfolio.preview": PortfolioPreview;
  "google.reauth.state": GoogleReauthState;
  "health.reauth.state": HealthReauthState;
  "pairing.code": PairingCode;
  "pairing.redeemed": PairingRedeemed;
  "devices.listed": DevicesListed;
  "task.trail": TaskTrail;
  "memory.exported": MemoryExported;
  "memory.listed": MemoryListed;
  "history.found": HistoryFound;
  "skill.listed": SkillListed;
  "memory.review.listed": MemoryReviewListed;
  "job.listed": JobListed;
  "job.notice": JobNotice;
  "learning.timeline.listed": LearningTimelineListed;
  "health.listed": HealthListed;
}

/** Payload type of each client -> server message. */
export interface ClientPayloads {
  "text.input": TextInput;
  "ptt.start": PttStart;
  "ptt.stop": PttStop;
  "ptt.audio": PttAudio;
  "action.decide": ActionDecide;
  "task.kill": TaskKill;
  "killswitch.all": Empty;
  "privacy.set": PrivacySet;
  "portfolio.unlock": PortfolioUnlock;
  "layout.save": LayoutSave;
  "clock.ping": ClockPing;
  "sync.request": SyncRequest;
  "stepup.verify": StepupVerify;
  "activity.ping": Empty;
  "portfolio.import": PortfolioImport;
  "portfolio.import.decide": PortfolioImportDecide;
  "portfolio.alert_rule": PortfolioAlertRule;
  "google.reauth": GoogleReauth;
  "health.reauth": HealthReauth;
  "markets.refresh": Empty;
  "pairing.create": PairingCreate;
  "pairing.cancel": PairingCancel;
  "device.list": Empty;
  "device.revoke": DeviceRevoke;
  "task.trail.get": TaskTrailGet;
  "memory.export": MemoryExport;
  "memory.list": Empty;
  "memory.forget": MemoryForget;
  "memory.pin": MemoryPin;
  "memory.edit": MemoryEdit;
  "memory.settings": MemorySettingsSet;
  "memory.wipe": MemoryWipe;
  "history.search": HistorySearch;
  "history.forget": HistoryForget;
  "history.wipe": HistoryWipe;
  "skill.list": Empty;
  "skill.approve": SkillApprove;
  "skill.edit": SkillEdit;
  "skill.reject": SkillReject;
  "skill.disable": SkillDisable;
  "skill.delete": SkillDelete;
  "memory.review.list": Empty;
  "memory.review.approve": MemoryReviewApprove;
  "memory.review.reject": MemoryReviewReject;
  "job.list": Empty;
  "job.approve": JobApprove;
  "job.edit": JobEdit;
  "job.pause": JobPause;
  "job.reject": JobReject;
  "job.delete": JobDelete;
  "skill.restore": SkillRestore;
  "skill.duplicate.dismiss": SkillDuplicateDismiss;
  "learning.timeline": LearningTimeline;
  "health.get": Empty;
  "health.settings": HealthSettingsSet;
}
