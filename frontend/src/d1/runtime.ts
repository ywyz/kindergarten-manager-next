/**
 * P2a runtime boundary: the explicit run mode (desktop | web) and the only
 * door to the local pywebview bridge.
 *
 * - desktop: keeps the restricted local bridge (pywebview + per-launch token,
 *   exact loopback Host/Origin enforced by the local backend guard).
 * - web: the browser entry.  It must NEVER read window.pywebview, must never
 *   send or hold the local X-App-Session token and has no local capabilities
 *   (file dialogs, updates, maintenance/backup, local API).  There is no
 *   fallback between the two modes: the entry chooses one explicitly.
 *
 * The web session is decided by the same-origin fixed server boundary
 * (GET /api/web/session).  The page never reads identity from the URL,
 * local/session storage or any self-declared field; only a strict, validated
 * 200 response counts.
 */
import { hostGlobal, type PywebviewGlobal } from './bridge.ts'

export type RuntimeMode = 'desktop' | 'web'

export interface RuntimeCapabilities {
  readonly bridge: boolean
  readonly hostFiles: boolean
  readonly update: boolean
  readonly maintenance: boolean
  readonly localApi: boolean
}

export const DESKTOP_CAPABILITIES: RuntimeCapabilities = Object.freeze({
  bridge: true,
  hostFiles: true,
  update: true,
  maintenance: true,
  localApi: true,
})

export const WEB_CAPABILITIES: RuntimeCapabilities = Object.freeze({
  bridge: false,
  hostFiles: false,
  update: false,
  maintenance: false,
  localApi: false,
})

// Default stays desktop so the existing desktop test harnesses (which set
// window.pywebview without installing a runtime) keep their exact behaviour.
let runtimeMode: RuntimeMode = 'desktop'

export function installRuntime(mode: RuntimeMode): void {
  runtimeMode = mode === 'web' ? 'web' : 'desktop'
}

export function isWebRuntime(): boolean {
  return runtimeMode === 'web'
}

export function runtimeCapabilities(): RuntimeCapabilities {
  return runtimeMode === 'web' ? WEB_CAPABILITIES : DESKTOP_CAPABILITIES
}

/**
 * Desktop-only pywebview global.  In web mode this returns undefined WITHOUT
 * touching window.pywebview (a fake/stale bridge must not be probed either).
 */
export function runtimeHost(): PywebviewGlobal | undefined {
  if (runtimeMode === 'web') return undefined
  return hostGlobal()
}

// ---------------------------------------------------------------------------
// Synthetic web session boundary (same-origin fixed server)
// ---------------------------------------------------------------------------

export const WEB_SESSION_PATH = '/api/web/session'

export interface WebIdentity {
  site: string
  kindergarten: string
  teacher: string
  class_id: string
  profile_id: string
  device: string
  session_generation: number
  editor_generation: number
  date: string
}

export type WebSessionStatus =
  | 'ready'
  | 'unauthenticated'
  | 'rejected'
  | 'revoked'
  | 'unknown'
  | 'invalid'
  | 'stale'

export interface WebSessionResult {
  garden?: GardenSession | null
  status: WebSessionStatus
  identity?: WebIdentity
  code?: string
  message?: string
  ticket: number
  /** P2.6 round 3: present ONLY when every recovery field validated. */
  recovery?: WebRecoveryGrant
  /** P2.6 round 5: the synthetic boundary sent a recovery object that is
   *  explicitly invalid or already expired.  The page must LOCK (fail closed):
   *  it must not show in-memory old drafts nor fall back to the off path. */
  recoveryBlocked?: 'expired' | 'invalid'
}

let webTicket = 0

function isText(value: unknown, max = 120): value is string {
  return typeof value === 'string' && value.trim().length > 0 && value.length <= max
}

/** Real calendar date only (rejects e.g. 2026-02-30 or month 13). */
export function validWebDate(text: string): boolean {
  const m = /^(\d{4})-(\d{2})-(\d{2})$/.exec(text)
  if (!m) return false
  const y = Number(m[1])
  const mo = Number(m[2])
  const d = Number(m[3])
  if (mo < 1 || mo > 12 || d < 1) return false
  const leap = (y % 4 === 0 && y % 100 !== 0) || y % 400 === 0
  const days = [31, leap ? 29 : 28, 31, 30, 31, 30, 31, 31, 30, 31, 30, 31]
  return d <= days[mo - 1]
}

/** Strictly validate the boundary identity payload; anything else is rejected. */
export function validateWebIdentity(raw: unknown): WebIdentity | null {
  if (!raw || typeof raw !== 'object') return null
  const r = raw as Record<string, unknown>
  const out: Partial<WebIdentity> = {}
  for (const key of ['site', 'kindergarten', 'teacher', 'class_id', 'profile_id', 'device'] as const) {
    if (!isText(r[key])) return null
    out[key] = r[key] as string
  }
  for (const key of ['session_generation', 'editor_generation'] as const) {
    const v = r[key]
    if (typeof v !== 'number' || !Number.isSafeInteger(v) || v < 1) return null
    out[key] = v
  }
  if (!isText(r.date) || !validWebDate(r.date as string)) return null
  out.date = r.date as string
  return out as WebIdentity
}

/**
 * Read the synthetic session from the same-origin boundary.
 *
 * Every call takes a new ticket; a response whose ticket is no longer the
 * latest is reported as ``stale`` and must be discarded by the caller (the
 * same page may switch session/profile generations while a read is in
 * flight).  Only relative same-origin GET is used: no X-App-Session header,
 * no credentials in JS memory, no URL/storage identity.
 */
export async function readWebSession(): Promise<WebSessionResult> {
  const ticket = ++webTicket
  const stale = (): boolean => ticket !== webTicket
  let response: Response
  try {
    response = await fetch(WEB_SESSION_PATH, {
      method: 'GET',
      headers: { 'cache-control': 'no-store', accept: 'application/json' },
      mode: 'same-origin',
      credentials: 'same-origin',
      redirect: 'error',
    })
  } catch {
    // Transport failure (including a refused redirect): fixed text only, no
    // exception text and no server-provided strings.
    if (stale()) return { status: 'stale', ticket }
    return { status: 'unknown', code: 'WEB_SESSION_UNKNOWN', ticket }
  }
  if (stale()) return { status: 'stale', ticket }
  // A redirect must never switch the identity: refuse instead of following.
  if ((response as { redirected?: boolean }).redirected === true) {
    return { status: 'invalid', code: 'WEB_SESSION_REDIRECTED', ticket }
  }
  const respUrl = (response as { url?: unknown }).url
  if (typeof respUrl === 'string' && respUrl.length > 0) {
    const loc = (typeof window !== 'undefined'
      ? (window as unknown as { location?: { origin?: string } }).location
      : undefined)
    const origin = loc?.origin
    if (typeof origin === 'string' && origin.length > 0 && !respUrl.startsWith(origin + '/')) {
      return { status: 'invalid', code: 'WEB_SESSION_CROSS_ORIGIN', ticket }
    }
  }
  const payload = await response.json().catch(() => null)
  if (stale()) return { status: 'stale', ticket }
  // From here on only fixed classification codes leave this function; an
  // arbitrary server error.code / message is never passed through or shown.
  if (response.status === 200) {
    const p = payload as {
      authenticated?: unknown
      identity?: unknown
      boundary?: unknown
      recovery?: unknown
    } | null
    if (!p || p.authenticated !== true) {
      return { status: 'invalid', code: 'WEB_SESSION_INVALID', ticket }
    }
    const identity = validateWebIdentity(p.identity)
    if (!identity) return { status: 'invalid', code: 'WEB_SESSION_INVALID', ticket }
    const result: WebSessionResult = { status: 'ready', identity, ticket }
    // P2.6 round 3/5: the optional recovery capability enables ONLY when the
    // boundary is the synthetic web and every recovery field validates.
    // Absence leaves the round-2 behaviour untouched (no recovery UI, zero
    // storage access, zero extra requests).  A PRESENT but explicitly invalid
    // or already expired expires_at is reported as blocked (fail closed).
    if (p.boundary === 'kindergarten') {
      const garden = gardenSession(payload)
      if (!garden) return { status: 'invalid', ticket, garden: null }
      result.garden = garden
    } else if (p.boundary === 'synthetic-web') {
      const parsed = parseWebRecovery(p.recovery, Date.now())
      if (parsed.kind === 'ok') result.recovery = parsed.grant
      else if (parsed.kind === 'blocked') result.recoveryBlocked = parsed.reason
    }
    return result
  }
  if (payload?.boundary === 'kindergarten') {
    return { status: response.status === 401 ? 'unauthenticated' : 'revoked', ticket, garden: null }
  }
  const serverCode = (payload as { error?: { code?: unknown } } | null)?.error?.code
  if (response.status === 401) {
    return { status: 'unauthenticated', code: 'WEB_SESSION_REQUIRED', ticket }
  }
  if (response.status === 403) {
    if (serverCode === 'WEB_SESSION_REVOKED' || serverCode === 'WEB_DEVICE_REVOKED') {
      return { status: 'revoked', code: 'WEB_SESSION_REVOKED', ticket }
    }
    return { status: 'rejected', code: 'WEB_SESSION_REJECTED', ticket }
  }
  return { status: 'unknown', code: 'WEB_SESSION_UNKNOWN', ticket }
}

// ---------------------------------------------------------------------------
// P2.6 round 3: optional cold-open recovery (capability-gated)
// ---------------------------------------------------------------------------

/**
 * A server-verified recovery grant.  The slot is an opaque handle (>=16
 * random chars, NOT a credential); the raw 32-byte AES-GCM-256 key lives in
 * page memory only and is never persisted, exported or rendered.
 * Round 5: the grant is bound to an ABSOLUTE expiry (epoch ms) and may carry
 * the read-only previous key during a normal key rotation (old_key_b64).
 */
export interface WebRecoveryGrant {
  slot: string
  /** Always an ArrayBuffer-backed copy: WebCrypto importKey requires it. */
  key: Uint8Array<ArrayBuffer>
  /** Absolute epoch milliseconds; recovery is locked at/after this instant. */
  expiresAt: number
  /** True when the synthetic boundary sent no expires_at: bounded by a FINITE
   *  local default for this page session only — never a real authorization. */
  defaultBound: boolean
  /** Previous key, READ-ONLY, present only during a normal key rotation. */
  oldKey?: Uint8Array<ArrayBuffer>
}

/** Finite local upper bound when a legacy synthetic boundary omits expires_at. */
export const DEFAULT_RECOVERY_BOUND_MS = 30 * 60 * 1000

export interface WebOpenedRecovery {
  payload: WebRecoveryPayload
  /** True when the envelope could only be opened with the previous key. */
  usedOldKey: boolean
}

/** Sealed pending payload (exists in clear ONLY inside page memory). */
export interface WebRecoveryPayload {
  draft: string
  op_no: string
  baseline: number
  content_fp: string
  submitted: boolean
}

/** The ONLY thing ever persisted: format number + fresh random IV + ciphertext. */
export interface WebRecoveryEnvelope {
  schema: 1
  iv_b64: string
  ct_b64: string
}

export interface WebOpSubmission {
  op_no: string
  baseline: number
  content_fp: string
}

export type WebOpResult =
  | { kind: 'matched'; result_version: number }
  | { kind: 'unknown' }
  | { kind: 'conflict' }
  | { kind: 'not_found' }
  | { kind: 'invalid' }

export const WEB_PENDING_PATH = '/api/web/pending-operations'

const WEB_OP_NO_RE = /^[A-Za-z0-9][A-Za-z0-9_-]{0,31}$/

/** Safe short operation numbers only (supports O1); empty stays unsent. */
export function validWebOpNo(value: unknown): value is string {
  return typeof value === 'string' && WEB_OP_NO_RE.test(value)
}

/** Base64 → bytes.  The result is ALWAYS a definite ArrayBuffer-backed copy:
 *  WebCrypto BufferSource parameters (TS 5.7+ lib.dom) only accept
 *  ArrayBuffer-backed views, never an ArrayBufferLike-typed Uint8Array. */
function b64ToBytes(text: string): Uint8Array<ArrayBuffer> {
  const bin = atob(text)
  const out = new Uint8Array(bin.length)
  for (let i = 0; i < bin.length; i += 1) out[i] = bin.charCodeAt(i)
  return out
}

function bytesToB64(bytes: Uint8Array): string {
  let bin = ''
  for (let i = 0; i < bytes.length; i += 1) bin += String.fromCharCode(bytes[i])
  return btoa(bin)
}

/** Full 64-hex SHA-256 of the UTF-8 draft (only this digest is ever sent). */
export async function sha256Hex(text: string): Promise<string> {
  const digest = await crypto.subtle.digest('SHA-256', new TextEncoder().encode(text))
  return Array.from(new Uint8Array(digest), (b) => b.toString(16).padStart(2, '0')).join('')
}

/** Collision-free full-domain key (the 9 identity fields). */
export function webDomainKey(identity: WebIdentity): string {
  return JSON.stringify([
    identity.site,
    identity.kindergarten,
    identity.teacher,
    identity.class_id,
    identity.profile_id,
    identity.device,
    identity.date,
    identity.session_generation,
    identity.editor_generation,
  ])
}

/** AAD binds every envelope to the current origin AND the complete domain. */
export function webRecoveryAad(origin: string, identity: WebIdentity): string {
  return `${origin}\u0000${webDomainKey(identity)}`
}

type WebRecoveryParse =
  | { kind: 'absent' }
  | { kind: 'ok'; grant: WebRecoveryGrant }
  | { kind: 'blocked'; reason: 'expired' | 'invalid' }

/**
 * Strictly parse the synthetic recovery object.
 *  - absent/null                     → capability off (round-2 behaviour)
 *  - explicit expires_at invalid     → blocked 'invalid'  (LOCK, fail closed)
 *  - explicit expires_at <= now      → blocked 'expired'  (LOCK, fail closed)
 *  - expires_at absent (legacy)      → grant bounded by a finite local default
 *    for this page session only; NEVER a real authorization
 *  - old_key_b64 optional, read-only, 32 bytes when present (strict)
 */
export function parseWebRecovery(raw: unknown, nowMs: number): WebRecoveryParse {
  if (raw === undefined || raw === null) return { kind: 'absent' }
  if (typeof raw !== 'object') return { kind: 'blocked', reason: 'invalid' }
  const r = raw as Record<string, unknown>
  if (r.alg !== 'A256GCM') return { kind: 'blocked', reason: 'invalid' }
  if (typeof r.slot !== 'string' || r.slot.length < 16 || r.slot.length > 120) return { kind: 'blocked', reason: 'invalid' }
  if (!/^[A-Za-z0-9_-]+$/.test(r.slot)) return { kind: 'blocked', reason: 'invalid' }
  if (typeof r.key_b64 !== 'string' || r.key_b64.length === 0 || r.key_b64.length > 200) return { kind: 'blocked', reason: 'invalid' }
  let key: Uint8Array<ArrayBuffer>
  try {
    key = b64ToBytes(r.key_b64)
  } catch {
    return { kind: 'blocked', reason: 'invalid' }
  }
  if (key.length !== 32) return { kind: 'blocked', reason: 'invalid' }
  let oldKey: Uint8Array<ArrayBuffer> | undefined
  if (r.old_key_b64 !== undefined && r.old_key_b64 !== null) {
    if (typeof r.old_key_b64 !== 'string' || r.old_key_b64.length === 0 || r.old_key_b64.length > 200) return { kind: 'blocked', reason: 'invalid' }
    try {
      oldKey = b64ToBytes(r.old_key_b64)
    } catch {
      return { kind: 'blocked', reason: 'invalid' }
    }
    if (oldKey.length !== 32) return { kind: 'blocked', reason: 'invalid' }
  }
  let expiresAt: number
  let defaultBound = false
  if (r.expires_at !== undefined) {
    const e = r.expires_at
    // Absolute epoch milliseconds only: strings, NaN, non-safe integers and
    // non-positive values are EXPLICITLY invalid (locked, never "off").
    if (typeof e !== 'number' || !Number.isFinite(e) || !Number.isSafeInteger(e) || e <= 0) {
      return { kind: 'blocked', reason: 'invalid' }
    }
    if (e <= nowMs) return { kind: 'blocked', reason: 'expired' }
    expiresAt = e
  } else {
    expiresAt = nowMs + DEFAULT_RECOVERY_BOUND_MS
    defaultBound = true
  }
  const grant: WebRecoveryGrant = oldKey
    ? { slot: r.slot, key, expiresAt, defaultBound, oldKey }
    : { slot: r.slot, key, expiresAt, defaultBound }
  return { kind: 'ok', grant }
}

export interface GardenSession {
  account?: string
  device_key_id: string | null
  identity: WebIdentity
  slot: string
  guard: string
  plan_id: string
  head: number
  key_version: number
  rotation_id: string | null
  expires_at: number
}

export function gardenSession(raw: unknown): GardenSession | null {
  if (!raw || typeof raw !== 'object') return null
  const data = raw as Record<string, unknown>
  const identity = validateWebIdentity(data.identity)
  const id = (x: unknown): x is string => typeof x === 'string' && /^[a-f0-9]{32}$/.test(x)
  const positive = (x: unknown): x is number => typeof x === 'number' && Number.isSafeInteger(x) && x > 0
  const deviceKey = data.device_key_id
  if (!(deviceKey === null || (typeof deviceKey === 'string' && /^[a-f0-9]{64}$/.test(deviceKey))) ||
      !identity || data.boundary !== 'kindergarten' || data.authenticated !== true ||
      !id(data.slot) || !id(data.plan_id) || typeof data.guard !== 'string' ||
      !/^[a-f0-9]{64}$/.test(data.guard) || !positive(data.head) || !positive(data.key_version) ||
      !(data.rotation_id === null || id(data.rotation_id)) ||
      !positive(data.expires_at) || data.expires_at <= Date.now()) return null
  if (data.account !== undefined && (typeof data.account !== 'string' || !data.account)) return null
  return { identity, account: data.account as string | undefined,
    device_key_id: deviceKey, slot: data.slot, plan_id: data.plan_id, head: data.head,
    guard: data.guard, key_version: data.key_version, rotation_id: data.rotation_id,
    expires_at: data.expires_at }
}

export class GardenError extends Error {
  readonly status: number
  readonly code: string

  constructor(status: number, code: string) {
    super('园所请求未确认')
    this.status = status
    this.code = code
  }
}

export async function gardenRequest(path: string, session?: GardenSession, body?: object) {
  const response = await fetch('/api/web/' + path, {
    method: body ? 'POST' : 'GET', mode: 'same-origin', credentials: 'same-origin',
    redirect: 'error', cache: 'no-store', headers: {
      ...(session ? { 'X-KG-Page': session.guard } : {}),
      ...(body ? { 'Content-Type': 'application/json' } : {}),
    }, body: body ? JSON.stringify(body) : undefined,
  })
  const data = await response.json().catch(() => null)
  if (response.status !== (path === 'register' ? 201 : 200) || !data || typeof data !== 'object' || response.redirected)
    throw new GardenError(response.status, data?.error?.code ?? '')
  return data as Record<string, unknown>
}

export function matchesGardenVersion(data: Record<string, unknown>, session: GardenSession,
    payload: WebRecoveryPayload, requireBody: boolean): boolean {
  return data.status === 'matched' && data.plan_id === session.plan_id &&
    data.op_no === payload.op_no && data.baseline === payload.baseline &&
    data.content_fp === payload.content_fp && data.version === payload.baseline + 1 &&
    data.result_version === data.version && (!requireBody || data.body === payload.draft)
}

async function sealRecoveryPayloadWithKey(
  keyBytes: Uint8Array<ArrayBuffer>,
  origin: string,
  identity: WebIdentity,
  payload: WebRecoveryPayload,
): Promise<WebRecoveryEnvelope | null> {
  try {
    const key = await crypto.subtle.importKey('raw', keyBytes, 'AES-GCM', false, ['encrypt'])
    const iv = crypto.getRandomValues(new Uint8Array(12))
    const plain = new TextEncoder().encode(JSON.stringify(payload))
    const aad = new TextEncoder().encode(webRecoveryAad(origin, identity))
    const ct = await crypto.subtle.encrypt({ name: 'AES-GCM', iv, additionalData: aad }, key, plain)
    return { schema: 1, iv_b64: bytesToB64(iv), ct_b64: bytesToB64(new Uint8Array(ct)) }
  } catch {
    return null
  }
}

export async function sealRecoveryPayload(
  grant: WebRecoveryGrant,
  origin: string,
  identity: WebIdentity,
  payload: WebRecoveryPayload,
): Promise<WebRecoveryEnvelope | null> {
  return sealRecoveryPayloadWithKey(grant.key, origin, identity, payload)
}

async function decryptRecoveryEnvelope(
  keyBytes: Uint8Array<ArrayBuffer>,
  origin: string,
  identity: WebIdentity,
  envelope: unknown,
): Promise<WebRecoveryPayload | null> {
  if (!envelope || typeof envelope !== 'object') return null
  const e = envelope as Record<string, unknown>
  if (e.schema !== 1) return null
  if (typeof e.iv_b64 !== 'string' || typeof e.ct_b64 !== 'string') return null
  try {
    const iv = b64ToBytes(e.iv_b64)
    if (iv.length !== 12) return null
    const ct = b64ToBytes(e.ct_b64)
    if (ct.length === 0) return null
    const key = await crypto.subtle.importKey('raw', keyBytes, 'AES-GCM', false, ['decrypt'])
    const aad = new TextEncoder().encode(webRecoveryAad(origin, identity))
    const plain = await crypto.subtle.decrypt({ name: 'AES-GCM', iv, additionalData: aad }, key, ct)
    const payload = JSON.parse(new TextDecoder().decode(plain)) as Record<string, unknown>
    if (typeof payload.draft !== 'string' || payload.draft.length > 100000) return null
    if (typeof payload.op_no !== 'string' || payload.op_no.length > 64) return null
    if (payload.op_no !== '' && !validWebOpNo(payload.op_no)) return null
    if (typeof payload.baseline !== 'number' || !Number.isSafeInteger(payload.baseline) || payload.baseline < 1) return null
    if (typeof payload.content_fp !== 'string' || !/^[0-9a-f]{64}$/.test(payload.content_fp)) return null
    if (typeof payload.submitted !== 'boolean') return null
    if (payload.content_fp !== (await sha256Hex(payload.draft as string))) return null
    return payload as unknown as WebRecoveryPayload
  } catch {
    return null
  }
}

/**
 * Open a sealed envelope with the CURRENT key; during a normal key rotation
 * (old_key_b64 present) fall back to the READ-ONLY previous key.  ANY failure
 * — wrong/rotated key, tampered bytes, origin or domain mismatch (AAD),
 * corrupt shape — returns null.  The stored envelope is NEVER deleted or
 * displayed by this function; the caller keeps it, hides everything and
 * continues.
 */
export async function openRecoveryEnvelope(
  grant: WebRecoveryGrant,
  origin: string,
  identity: WebIdentity,
  envelope: unknown,
): Promise<WebOpenedRecovery | null> {
  const current = await decryptRecoveryEnvelope(grant.key, origin, identity, envelope)
  if (current) return { payload: current, usedOldKey: false }
  if (grant.oldKey) {
    const old = await decryptRecoveryEnvelope(grant.oldKey, origin, identity, envelope)
    if (old) return { payload: old, usedOldKey: true }
  }
  return null
}

/**
 * Strictly verify a NEW ciphertext with the CURRENT write key only (no old
 * key fallback).  Used INSIDE the slot lock before a rotation replaces an old
 * record: the new bytes must be proven openable before the original is
 * touched.  Returns the decrypted payload or null.
 */
export async function verifyRecoveryEnvelope(
  grant: WebRecoveryGrant,
  origin: string,
  identity: WebIdentity,
  envelope: unknown,
): Promise<WebRecoveryPayload | null> {
  return decryptRecoveryEnvelope(grant.key, origin, identity, envelope)
}

// --- per-slot multi-record envelope storage (overwrite-verified) -----------

interface WebStore {
  getItem(k: string): string | null
  setItem(k: string, v: string): void
  removeItem(k: string): void
}

function webStorage(): WebStore | null {
  if (typeof window === 'undefined') return null
  let ls: unknown
  try {
    // Reading the localStorage property ITSELF can throw (SecurityError when
    // storage is blocked by the browser): that means "no storage" — never
    // "absent/empty" — so callers keep their input and refuse any write.
    ls = (window as unknown as { localStorage?: unknown }).localStorage
  } catch {
    return null
  }
  if (!ls || typeof ls !== 'object') return null
  const s = ls as Record<string, unknown>
  if (typeof s.getItem !== 'function' || typeof s.setItem !== 'function' || typeof s.removeItem !== 'function') return null
  return ls as WebStore
}

/**
 * Storage key of ONE record of a slot.  rid '' is the base record; any other
 * record uses a random suffixed id (`kgm.p2a.recovery.v1.<slot>.<rid>`), so
 * two pages (same text or not) each land their own independent ciphertext.
 */
export function recoveryEnvelopeKey(slot: string, rid = ''): string {
  return rid === '' ? `kgm.p2a.recovery.v1.${slot}` : `kgm.p2a.recovery.v1.${slot}.${rid}`
}

const RECORD_RID_RE = /^[A-Za-z0-9_-]{16,32}$/

/** Fresh RANDOM record id (never derived from the draft); null = no CSPRNG. */
export function newRecoveryRecordId(): string | null {
  try {
    const bytes = crypto.getRandomValues(new Uint8Array(16))
    return bytesToB64(bytes).replace(/\+/g, '-').replace(/\//g, '_').replace(/=+$/, '')
  } catch {
    return null
  }
}

/** Same-origin Web Lock namespace for a recovery slot (never persisted). */
export function recoveryLockName(slot: string): string {
  return `kgm.p2a.recovery.lock.v1.${slot}`
}

/** Per-record writer-ownership lock (in-memory Web Lock coordination only,
 *  never persisted).  It is derived from the SAME original record (slot+rid;
 *  ``''`` = base record) so two pages about to update/remove the same shared
 *  record contend BEFORE queuing on the global commit lock: the holder may
 *  update/remove that record in place; a contender writes a fresh independent
 *  rid instead and never trusts its own possibly-stale localStorage cache. */
export function recoveryRecordLockName(slot: string, rid: string): string {
  return `kgm.p2a.recovery.record-lock.v1.${slot}.${rid === '' ? 'base' : rid}`
}

/** Outcome of a locked envelope compare-set / compare-remove.
 *  'contended': another page holds this record's writer-ownership lock. */
export type WebEnvelopeCommit = 'ok' | 'conflict' | 'stale' | 'unavailable' | 'contended'

type WebLockInfo = { name: string; mode: 'exclusive' | 'shared' }

type WebLocksRequest = <T>(
  name: string,
  options: { mode?: 'exclusive' | 'shared'; ifAvailable?: boolean },
  callback: (lock: WebLockInfo | null) => T | Promise<T>,
) => Promise<T>

/** Web Locks accessor.  Absent/blocked locks report null so every caller
 *  fails closed: no compare-then-write ever runs without the exclusive lock. */
function webLocks(): { request: WebLocksRequest } | null {
  if (typeof window === 'undefined') return null
  let nav: unknown
  try {
    nav = (window as unknown as { navigator?: unknown }).navigator
  } catch {
    return null
  }
  if (!nav || typeof nav !== 'object') return null
  const locks = (nav as { locks?: unknown }).locks
  if (!locks || typeof locks !== 'object') return null
  if (typeof (locks as { request?: unknown }).request !== 'function') return null
  return locks as { request: WebLocksRequest }
}

/** Record locks currently held by THIS page (same-realm reentry bypass): an
 *  overlapping newer seal/clear in the same page must serialise on the global
 *  lock and supersede via stillValid/seq, not misread itself as another page. */
const heldRecordLocks = new Set<string>()

async function withRecordWriteRight(
  locks: { request: WebLocksRequest },
  slot: string,
  rid: string,
  expectedRaw: string | null,
  run: () => Promise<WebEnvelopeCommit>,
): Promise<WebEnvelopeCommit> {
  try {
    // A brand-new unique rid (non-base, expected absent) is already private to
    // this writer; shared/existing records need ownership before writing.
    if (expectedRaw === null && rid !== '') return await run()
    const recordLock = recoveryRecordLockName(slot, rid)
    if (heldRecordLocks.has(recordLock)) return await run()
    return await locks.request<WebEnvelopeCommit>(
      recordLock,
      { mode: 'exclusive', ifAvailable: true },
      async (lock) => {
        if (!lock) return 'contended'
        heldRecordLocks.add(recordLock)
        try {
          return await run()
        } finally {
          heldRecordLocks.delete(recordLock)
        }
      },
    )
  } catch {
    return 'unavailable'
  }
}

/** Raw stored string for this slot's BASE record (null when absent). */
export function readRecoveryEnvelopeRaw(slot: string): string | null {
  const state = readRecoveryEnvelopeState(slot)
  return state.ok ? state.raw : null
}

export interface WebRecoveryStorageState {
  ok: boolean
  raw: string | null
}

/** Read the slot's BASE record distinguishing "absent" from read failure. */
export function readRecoveryEnvelopeState(slot: string): WebRecoveryStorageState {
  return readRecoveryRecordState(slot, '')
}

/** Read ONE record (by slot + rid) distinguishing "absent" from read failure. */
export function readRecoveryRecordState(slot: string, rid: string): WebRecoveryStorageState {
  const store = webStorage()
  if (!store) return { ok: false, raw: null }
  try {
    return { ok: true, raw: store.getItem(recoveryEnvelopeKey(slot, rid)) }
  } catch {
    return { ok: false, raw: null }
  }
}

export interface WebRecoveryRecordRaw {
  rid: string
  key: string
  raw: string
}

export interface WebRecoveryRecordList {
  ok: boolean
  entries: WebRecoveryRecordRaw[]
}

/**
 * List every raw record of one slot: the base record (rid '') plus every
 * valid suffixed record.  A read/enumeration failure returns ok:false — never
 * a partial picture that a writer could mistake for "absent".
 */
export function listRecoveryRecordRaws(slot: string): WebRecoveryRecordList {
  const store = webStorage()
  if (!store) return { ok: false, entries: [] }
  try {
    const base = recoveryEnvelopeKey(slot)
    const prefix = base + '.'
    const entries: WebRecoveryRecordRaw[] = []
    const baseRaw = store.getItem(base)
    if (baseRaw !== null) entries.push({ rid: '', key: base, raw: baseRaw })
    const s = store as unknown as { key?: unknown; length?: unknown }
    if (typeof s.key !== 'function' || typeof s.length !== 'number') return { ok: false, entries: [] }
    const total = s.length
    for (let i = 0; i < total; i += 1) {
      // KEEP THE RECEIVER: Storage.prototype.key requires `this` to be the
      // Storage object — a detached `const k = s.key; k(i)` throws TypeError
      // ("Illegal invocation") in real browsers.  `s.key(i)` stays a method
      // call on the storage object itself.
      const k = (s as { key: (i: number) => unknown }).key(i)
      if (typeof k !== 'string' || !k.startsWith(prefix)) continue
      const rid = k.slice(prefix.length)
      if (!RECORD_RID_RE.test(rid)) continue
      const raw = store.getItem(k)
      if (raw !== null) entries.push({ rid, key: k, raw })
    }
    return { ok: true, entries }
  } catch {
    return { ok: false, entries: [] }
  }
}

/**
 * Write ONE record (slot + rid) ONLY under the exclusive Web Lock
 * ``kgm.p2a.recovery.lock.v1.<slot>``.  Inside the lock:
 *  1. the caller's authorization stillValid() is re-checked (identity switch /
 *     revoke / expiry / newer seal while waiting => 'stale');
 *  2. when given, verify() must prove the NEW ciphertext BEFORE replacing the
 *     original (normal key rotation: decrypt the new bytes with the current
 *     key; failure => 'unavailable', the original stays untouched);
 *  3. the FULL stored raw string of THAT record must equal ``expectedRaw``
 *     (null = expected absent) before the compare-set runs.
 * - 'ok': written.  - 'conflict': stored bytes changed — never overwritten.
 * - 'stale': authorization was false inside the lock (nothing read/written).
 * - 'unavailable': no locks / rejected / storage failure / verify failed.
 * - 'contended': another page holds this record's writer-ownership lock; this
 *   writer must land as a fresh independent record instead of touching it.
 */
export async function writeRecoveryEnvelope(
  slot: string,
  rid: string,
  envelope: WebRecoveryEnvelope,
  expectedRaw: string | null,
  stillValid: () => boolean,
  verify?: () => Promise<boolean>,
): Promise<WebEnvelopeCommit> {
  const locks = webLocks()
  if (!locks) return 'unavailable'
  const run = (): Promise<WebEnvelopeCommit> => locks.request<WebEnvelopeCommit>(recoveryLockName(slot), { mode: 'exclusive' }, async (): Promise<WebEnvelopeCommit> => {
    if (!stillValid()) return 'stale'
    if (verify) {
      let verified = false
      try {
        verified = await verify()
      } catch {
        verified = false
      }
      if (!verified) return 'unavailable'
      if (!stillValid()) return 'stale'
    }
    const store = webStorage()
    if (!store) return 'unavailable'
    const key = recoveryEnvelopeKey(slot, rid)
    let current: string | null
    try {
      current = store.getItem(key)
    } catch {
      // A FAILED verification read is NOT "absent": with expectedRaw === null
      // that misreading would let the write clobber a really stored record.
      return 'unavailable'
    }
    if (current !== expectedRaw) return 'conflict'
    try {
      store.setItem(key, JSON.stringify(envelope))
      return 'ok'
    } catch {
      return 'unavailable'
    }
  })
  return await withRecordWriteRight(locks, slot, rid, expectedRaw, run)
}

/** Verified removal of ONE record we own (slot + rid): same per-record
 *  writer-ownership + global exclusive lock, in-lock stillValid() re-check and
 *  full-raw compare-remove.  A contended record belongs to another writer and
 *  is never removed. */
export async function removeRecoveryEnvelope(
  slot: string,
  rid: string,
  expectedRaw: string,
  stillValid: () => boolean,
): Promise<WebEnvelopeCommit> {
  const locks = webLocks()
  if (!locks) return 'unavailable'
  const run = (): Promise<WebEnvelopeCommit> => locks.request<WebEnvelopeCommit>(recoveryLockName(slot), { mode: 'exclusive' }, (): WebEnvelopeCommit => {
    if (!stillValid()) return 'stale'
    const store = webStorage()
    if (!store) return 'unavailable'
    const key = recoveryEnvelopeKey(slot, rid)
    let current: string | null
    try {
      current = store.getItem(key)
    } catch {
      // Read failure is never "absent": refuse rather than risk a wrong removal.
      return 'unavailable'
    }
    if (current !== expectedRaw) return 'conflict'
    try {
      store.removeItem(key)
      return 'ok'
    } catch {
      return 'unavailable'
    }
  })
  return await withRecordWriteRight(locks, slot, rid, expectedRaw, run)
}

// --- pending-operation endpoints (synthetic digest only, never plaintext) ---

function parseOpEcho(
  payload: unknown,
  expected: WebOpSubmission,
  expectedSlot: string,
): WebOpResult {
  // BOTH the POST 201 and the GET 200 matched receipts must echo the bound
  // slot exactly — an omitted or mismatched slot is never a receipt.
  const p = payload as Record<string, unknown> | null
  if (!p || typeof p !== 'object') return { kind: 'invalid' }
  if (p.slot !== expectedSlot) return { kind: 'invalid' }
  if (p.op_no !== expected.op_no) return { kind: 'invalid' }
  if (p.baseline !== expected.baseline) return { kind: 'invalid' }
  if (p.content_fp !== expected.content_fp) return { kind: 'invalid' }
  if (p.status !== 'matched') return { kind: 'invalid' }
  if (typeof p.result_version !== 'number' || !Number.isSafeInteger(p.result_version)) return { kind: 'invalid' }
  if (p.result_version !== expected.baseline + 1) return { kind: 'invalid' }
  return { kind: 'matched', result_version: p.result_version }
}

/** POST the pending operation.  Body: op_no/baseline/content_fp/slot — no draft text. */
export async function submitWebPendingOperation(
  grant: WebRecoveryGrant,
  submission: WebOpSubmission,
): Promise<WebOpResult> {
  let response: Response
  try {
    response = await fetch(WEB_PENDING_PATH, {
      method: 'POST',
      headers: {
        'cache-control': 'no-store',
        accept: 'application/json',
        'content-type': 'application/json',
      },
      mode: 'same-origin',
      credentials: 'same-origin',
      redirect: 'error',
      body: JSON.stringify({ ...submission, slot: grant.slot }),
    })
  } catch {
    return { kind: 'unknown' }
  }
  if ((response as { redirected?: boolean }).redirected === true) return { kind: 'unknown' }
  const payload = await response.json().catch(() => null)
  if (response.status === 201) return parseOpEcho(payload, submission, grant.slot)
  if (response.status === 409) {
    const p = payload as { status?: unknown } | null
    if (p && p.status === 'conflict') return { kind: 'conflict' }
    return { kind: 'invalid' }
  }
  return { kind: 'unknown' }
}

/** Look up a lost-answer submission by the ORIGINAL op_no (X-Recovery-Slot header). */
export async function lookupWebPendingOperation(
  grant: WebRecoveryGrant,
  submission: WebOpSubmission,
): Promise<WebOpResult> {
  let response: Response
  try {
    response = await fetch(`${WEB_PENDING_PATH}/${encodeURIComponent(submission.op_no)}`, {
      method: 'GET',
      headers: {
        'cache-control': 'no-store',
        accept: 'application/json',
        'x-recovery-slot': grant.slot,
      },
      mode: 'same-origin',
      credentials: 'same-origin',
      redirect: 'error',
    })
  } catch {
    return { kind: 'unknown' }
  }
  if ((response as { redirected?: boolean }).redirected === true) return { kind: 'unknown' }
  const payload = await response.json().catch(() => null)
  if (response.status === 200) {
    const p = payload as { status?: unknown } | null
    if (p && p.status === 'unknown') return { kind: 'unknown' }
    return parseOpEcho(payload, submission, grant.slot)
  }
  if (response.status === 404) return { kind: 'not_found' }
  if (response.status === 409) {
    const p = payload as { status?: unknown } | null
    if (p && p.status === 'conflict') return { kind: 'conflict' }
    return { kind: 'invalid' }
  }
  return { kind: 'unknown' }
}
