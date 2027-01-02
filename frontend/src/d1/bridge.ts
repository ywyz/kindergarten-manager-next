/**
 * D1 host bridge: bootstrap/session collection, page_ready handshake and the
 * close handshake helpers (complete_close + get_close_state fallback).
 *
 * The host API is pywebview's ``window.pywebview.api``; the token from
 * get_bootstrap stays in the client's module memory only. The pure helpers
 * (resolveCloseOutcome, waitForApi) are regression-tested under Node.
 */

import type { AppIdentity, UpdateStatus, UpdateStorageResult } from './update'
import type {
  BackupRestoreHost,
  BackupTargetSelection,
  CancelAck,
  MaintenanceLookupRef,
  MaintenanceOperationRef,
  MaintenanceQuery,
  MaintenanceStatus,
  RestorePreviewView,
  RestoreSelection,
} from './backupMaintenance'

export const BRIDGE_PROTOCOL = 1

export interface SaveDocxResult {
  status?: string
  code?: string
  message?: string
  filename?: string
  bytes?: number
}

export interface SaveObservationExportResult {
  status?: string
  code?: string
  message?: string
  filename?: string
  bytes?: number
  export_id?: string
  attempt_id?: string
  receipt_pending?: boolean
}

export interface SaveListeningExportResult {
  status: 'saved' | 'canceled' | 'failed' | 'pending' | 'unknown'
  code?: string
  message?: string
  filename?: string
  export_id?: string
  bytes?: number
  result_hash?: string
}

/**
 * Weekly native delivery result. This is deliberately strict: generation is
 * never reported as ``saved``; a lost reply is ``unknown`` and a durable
 * receipt still pending is ``pending``.
 */
export interface SaveWeeklyExportResult {
  status: 'saved' | 'canceled' | 'failed' | 'pending' | 'unknown'
  code?: string
  message?: string
  filename?: string
  export_id?: string
  attempt_id?: string
  bytes?: number
  receipt_pending?: boolean
}

export interface HostApi {
  get_ui_state?: () => Promise<{
    setup_guide_seen?: boolean
    setup_services_seen?: boolean
  }>
  set_ui_state?: (payload: {
    setup_guide_seen?: boolean
    setup_services_seen?: boolean
  }) => Promise<{
    ok?: boolean
    setup_guide_seen?: boolean
    setup_services_seen?: boolean
    error?: { code?: string; message?: string }
  }>
  get_bootstrap?: () => Promise<{
    bridge_protocol?: number
    launch_token?: string
    page_ticket?: string
    /** This host instance belongs to exactly one document generation. */
    document_generation?: number
    /** An old host after a restore: never issues a new launch token. */
    retired?: boolean
    /** Display-only restore completion/protection text; never a path capability. */
    maintenance_notice?: string
    /** Trusted release capability: full or stable-plans. */
    release_profile?: string
    /** Module keys reachable in this release; absent means the full preview. */
    allowed_modules?: string[]
    update_install?: {
      plan_id: string
      nonce: string
      version: string
      build_id: string
    } | null
  }>
  page_ready?: (payload: {
    bridge_protocol: number
    page_ticket?: string
    update_install?: {
      plan_id: string
      nonce: string
      version: string
      build_id: string
    } | null
  }) => Promise<{
    accepted?: boolean
    host_protocol?: number
    update_install_error?: string
  }>
  page_business_ready?: (payload: {
    page_ticket?: string
  }) => Promise<{
    accepted?: boolean
    document_generation?: number
  }>
  complete_close?: (payload: {
    close_request_id: string
    allow: boolean
    /** D2 §4.3: required when the host reports live AI tasks. */
    task_choice?: 'keep_waiting' | 'stop_and_exit'
  }) => Promise<{ accepted?: boolean; state?: string }>
  get_close_state?: (payload: {
    close_request_id: string
  }) => Promise<{ state?: string }>
  save_docx?: (payload: {
    request_id: string
    filename: string
    payload_base64: string
  }) => Promise<SaveDocxResult>
  get_save_result?: (payload: {
    request_id: string
  }) => Promise<SaveDocxResult>
  save_observation_export?: (payload: {
    export_id: string
    filename: string
  }) => Promise<SaveObservationExportResult>
  get_observation_export_result?: (payload: {
    export_id: string
    filename?: string
  }) => Promise<SaveObservationExportResult>
  save_listening_export?: (payload: {
    export_id: string
    filename: string
  }) => Promise<SaveListeningExportResult>
  get_listening_export_result?: (payload: {
    export_id: string
    filename?: string
  }) => Promise<SaveListeningExportResult>
  reconcile_observation_export_result?: (payload: {
    export_id: string
    filename?: string
  }) => Promise<SaveObservationExportResult>
  save_weekly_export?: (payload: {
    export_id: string
    filename: string
  }) => Promise<SaveWeeklyExportResult>
  get_weekly_export_result?: (payload: {
    export_id: string
    filename: string
  }) => Promise<SaveWeeklyExportResult>
  get_app_identity?: () => Promise<AppIdentity>
  check_for_update?: () => Promise<UpdateStatus>
  set_update_channel?: (channel: string) => Promise<UpdateStatus>
  start_update_download?: () => Promise<UpdateStatus>
  cancel_update_download?: () => Promise<UpdateStatus>
  install_update?: () => Promise<{
    accepted?: boolean
    state?: string
    reason?: string
    plan_id?: string
    install_available?: boolean
    update_state?: UpdateStatus
  }>
  get_update_state?: () => Promise<UpdateStatus>
  get_update_storage_stats?: () => Promise<UpdateStorageResult>
  cleanup_update_storage?: () => Promise<UpdateStorageResult>
  get_startup_maintenance_state?: () => Promise<{
    state: 'ready' | 'recovery_required'
    detail?: string
  }>
  choose_backup_target?: () => Promise<
    | { ok: true; target: { target_id: string; display_name: string } }
    | { ok: false; canceled: true }
    | { error: { code: string; message: string } }
  >
  choose_restore_source?: () => Promise<
    | {
        ok: true
        selection: { selection_id: string; display_name: string; encrypted: boolean }
      }
    | { ok: false; canceled: true }
    | { error: { code: string; message: string } }
  >
  start_backup?: (payload: {
    request_id: string
    target_id: string
    password: string | null
    explicit_plaintext: boolean
    backup_mode?: 'full' | 'incremental'
    include_ai_config?: boolean
  }) => Promise<MaintenanceOperationRef | { error: { code: string; message: string } }>
  start_restore_verify?: (payload: {
    request_id: string
    selection_id: string
    password: string | null
  }) => Promise<MaintenanceOperationRef | { error: { code: string; message: string } }>
  confirm_restore?: (payload: {
    request_id: string
    operation_id: string
    generation: number
    confirmation_token: string
  }) => Promise<MaintenanceOperationRef | { error: { code: string; message: string } }>
  query_maintenance?: (
    payload: Record<string, unknown>,
  ) => Promise<MaintenanceQuery | { state: 'unavailable' }>
  cancel_maintenance?: (
    payload: Record<string, unknown>,
  ) => Promise<CancelAck>
  /** WD1 batch 05 safe read-only continuity status (old hosts may omit). */
  get_backup_continuity_status?: () => Promise<unknown>
  get_continuity_status?: () => Promise<unknown>
  /** WD4 restricted workbench status and explicit action endpoints. */
  get_backup_workbench_status?: () => Promise<unknown>
  set_backup_workbench_unsaved_input?: (payload: {
    seq: number
    unsaved_input: boolean
    page_ticket: string
  }) => Promise<unknown>
  start_backup_workbench_check?: (payload?: Record<string, never>) => Promise<unknown>
  confirm_backup_workbench_target_consent?: (payload: {
    confirmed: true
    binding: string
  }) => Promise<unknown>
  confirm_backup_workbench_empty_target_root?: (payload: {
    confirmed: true
    binding: string
  }) => Promise<unknown>
  /** WD5 restricted continuation actions (old hosts may omit). */
  verify_backup_workbench_remote?: (payload: {
    binding: string
    password?: string
  }) => Promise<unknown>
  start_backup_workbench_continuation?: (payload: {
    binding: string
  }) => Promise<unknown>
  /** Page-side write barrier for close/update (observation create/import/…). */
  set_page_busy?: (payload: {
    busy: boolean
    seq: number
    page_ticket: string
  }) => Promise<{ accepted?: boolean; busy?: boolean; seq?: number }>
}

export interface PywebviewGlobal {
  api?: HostApi
}

export interface BridgeWaitOptions {
  timeoutMs?: number
  pollMs?: number
  now?: () => number
  sleep?: (ms: number) => Promise<void>
}

export const BRIDGE_READY_TIMEOUT_MS = 12000

export function hostGlobal(): PywebviewGlobal | undefined {
  return (window as unknown as { pywebview?: PywebviewGlobal }).pywebview
}

export function isBootstrapApiReady(
  host: PywebviewGlobal | null | undefined,
): boolean {
  return typeof host?.api?.get_bootstrap === 'function'
}

export async function waitForApi(
  available: () => boolean,
  options: BridgeWaitOptions = {},
): Promise<boolean> {
  const timeoutMs = options.timeoutMs ?? BRIDGE_READY_TIMEOUT_MS
  const pollMs = options.pollMs ?? 100
  const now = options.now ?? (() => Date.now())
  const sleep =
    options.sleep ??
    ((ms: number) => new Promise<void>((resolve) => setTimeout(resolve, ms)))
  if (available()) return true
  const deadline = now() + timeoutMs
  while (now() < deadline) {
    await sleep(pollMs)
    if (available()) return true
  }
  return false
}

/**
 * Page-side result of a close attempt (spec §11.3).
 * - ``closing``: the host accepted the final closing: keep the close freeze
 *   until the window is really destroyed; timeouts never unlock it.
 * - ``canceled`` / ``unknown``: the host explicitly reported this request
 *   canceled / not known: release the freeze and stay on the page.
 * - ``pending``: the host is still pending: keep the freeze and the request
 *   id, keep waiting (or let the aborted notification resolve it).
 * - ``unconfirmed``: the bridge could not answer (lost reply, failed
 *   queries): never interpreted as an explicit unknown — the freeze and the
 *   request id stay until the host confirms a terminal state.
 */
export type CloseOutcome =
  | 'closing'
  | 'canceled'
  | 'unknown'
  | 'pending'
  | 'unconfirmed'

export function resolveCloseOutcome(
  complete: { accepted?: boolean; state?: string } | null,
  queried: { state?: string } | null = null,
): CloseOutcome {
  // The host state is authoritative: once the final closing is allowed the
  // page keeps its close freeze, whatever the ack echo says.
  if (complete && complete.state === 'closing') return 'closing'
  if (queried && queried.state === 'closing') return 'closing'
  if (queried && queried.state === 'canceled') return 'canceled'
  if (queried && queried.state === 'unknown') return 'unknown'
  if (queried && queried.state === 'pending') return 'pending'
  if (complete && complete.state === 'canceled') return 'canceled'
  if (complete && complete.state === 'unknown') return 'unknown'
  if (complete && complete.state === 'pending') return 'pending'
  return 'unconfirmed'
}

export interface CloseCallHooks {
  completeClose?: (payload: {
    close_request_id: string
    allow: boolean
    task_choice?: 'keep_waiting' | 'stop_and_exit'
  }) => Promise<{ accepted?: boolean; state?: string }>
  queryCloseState?: (payload: {
    close_request_id: string
  }) => Promise<{ state?: string }>
  /** Number of query attempts when the complete_close response is lost. */
  queryAttempts?: number
  delayMs?: number
  sleep?: (ms: number) => Promise<void>
}

export interface CloseConfirmHooks {
  queryCloseState?: (payload: {
    close_request_id: string
  }) => Promise<CloseStateAnswer>
  /** Attempts per confirmation stage (transport failures only). */
  attemptsPerStage?: number
  delayMs?: number
  /** Per-attempt bound: a hung bridge call never blocks the confirmation. */
  timeoutMs?: number
  sleep?: (ms: number) => Promise<void>
}

/**
 * One ``get_close_state`` answer. ``generation`` is the host-side,
 * monotonically increasing request generation bound to the answer: it is
 * present exactly when the queried id is the host's current request, so two
 * answers with the same generation certify that the same host request
 * instance answered both times (R1 §15.3).
 */
export interface CloseStateAnswer {
  state?: string
  generation?: number
}

/** A confirmed host request: the id is current at this generation. */
export interface CloseAuthority {
  generation: number
}

/**
 * Confirm that ``closeRequestId`` is the host's *current* close request
 * (R1, review §14.3/§15.3). The host answers ``pending`` only for its single
 * current request id and ``unknown`` for every other id, so a notification
 * that arrives out of order (a delayed older request) or after its own
 * timeout is detected here instead of being trusted by arrival order.
 *
 * Two consecutive ``pending`` answers are required, and both must carry the
 * same positive host generation. The generation binds the confirmation to
 * the host's authoritative old/new relationship: a lone answer can be stale
 * in transit — produced while this id was still current and delivered after
 * a newer request was already confirmed on the page — and the second answer
 * has exactly the same transit window. The caller therefore compares the
 * returned generation against the highest generation it already accepted,
 * after every await, and rejects anything not strictly newer.
 *
 * Any other explicit state (canceled / unknown / closing), a missing or
 * mismatching generation, or an unanswerable bridge returns ``null``: the
 * caller stays silent rather than acting on an unconfirmed request.
 */
export async function confirmCurrentCloseRequest(
  closeRequestId: string,
  hooks: CloseConfirmHooks = {},
): Promise<CloseAuthority | null> {
  const attempts = hooks.attemptsPerStage ?? 2
  const delayMs = hooks.delayMs ?? 120
  const timeoutMs = hooks.timeoutMs ?? 2000
  const sleep =
    hooks.sleep ??
    ((ms: number) => new Promise<void>((resolve) => setTimeout(resolve, ms)))
  const queryOnce = async (): Promise<CloseStateAnswer | null> => {
    for (let attempt = 0; attempt < attempts; attempt += 1) {
      let timer: ReturnType<typeof setTimeout> | null = null
      try {
        const answer = await Promise.race([
          hooks.queryCloseState?.({
            close_request_id: closeRequestId,
          }) ?? Promise.resolve(null),
          new Promise<null>((resolve) => {
            timer = setTimeout(() => resolve(null), timeoutMs)
          }),
        ])
        const state = (answer as CloseStateAnswer | null)?.state
        if (typeof state === 'string' && state) {
          return answer as CloseStateAnswer
        }
      } catch {
        // Transport failure: retried below; never treated as an answer.
      } finally {
        if (timer !== null) clearTimeout(timer)
      }
      if (attempt + 1 < attempts) await sleep(delayMs)
    }
    return null
  }
  const first = await queryOnce()
  if (!first || first.state !== 'pending') return null
  const second = await queryOnce()
  if (!second || second.state !== 'pending') return null
  const generation = first.generation
  if (
    typeof generation !== 'number' ||
    !Number.isInteger(generation) ||
    generation <= 0 ||
    second.generation !== generation
  ) {
    // Both answers must carry the same host generation: without it the
    // confirmation cannot be bound to the host's current request instance.
    return null
  }
  return { generation }
}

/**
 * Send complete_close; on a lost response query get_close_state (bounded).
 * A communication failure is reported as ``unconfirmed`` (never treated as
 * an explicit ``unknown``); ``pending`` means the host still holds the
 * request, so the caller keeps the close freeze and the request id.
 */
export async function completeCloseWithFallback(
  closeRequestId: string,
  allow: boolean,
  hooks: CloseCallHooks,
  taskChoice?: 'keep_waiting' | 'stop_and_exit',
): Promise<CloseOutcome> {
  const sleep =
    hooks.sleep ??
    ((ms: number) => new Promise<void>((resolve) => setTimeout(resolve, ms)))
  let complete: { accepted?: boolean; state?: string } | null = null
  let lost = false
  try {
    const payload: {
      close_request_id: string
      allow: boolean
      task_choice?: 'keep_waiting' | 'stop_and_exit'
    } = { close_request_id: closeRequestId, allow }
    if (taskChoice) payload.task_choice = taskChoice
    complete = (await hooks.completeClose?.(payload)) ?? null
  } catch {
    lost = true
  }
  if (!lost && complete) {
    const direct = resolveCloseOutcome(complete)
    if (
      direct === 'closing' ||
      direct === 'canceled' ||
      direct === 'unknown'
    ) {
      return direct
    }
    // pending / unconfirmed acks are confirmed through the bounded queries
    // below, which answer for this exact request id.
  }
  const attempts = hooks.queryAttempts ?? 3
  const delayMs = hooks.delayMs ?? 500
  let queried: { state?: string } | null = null
  let lastExplicit: CloseOutcome = 'unconfirmed'
  for (let i = 0; i < attempts; i += 1) {
    try {
      queried = (await hooks.queryCloseState?.({
        close_request_id: closeRequestId,
      })) ?? null
    } catch {
      queried = null
    }
    const resolved = resolveCloseOutcome(null, queried)
    if (resolved === 'closing' || resolved === 'canceled' || resolved === 'unknown') {
      return resolved
    }
    if (resolved === 'pending') lastExplicit = 'pending'
    await sleep(delayMs)
  }
  return lastExplicit
}

// ---------------------------------------------------------------------------
// Host → page callbacks (registered by the app shell)
// ---------------------------------------------------------------------------

export interface CloseCallbacks {
  /** ``generation`` is the host generation bound to this announcement (R1 §15.3) when the host provides it. */
  onRequestClose?: (closeRequestId: string, generation?: number) => void
  onCloseAborted?: (closeRequestId: string, reason: string) => void
}

export function registerPageHandlers(callbacks: CloseCallbacks): void {
  const target = window as unknown as { __kgmHandlers?: CloseCallbacks }
  target.__kgmHandlers = callbacks
}

// ---------------------------------------------------------------------------
// Typed backup/restore host adapter
// ---------------------------------------------------------------------------

function maintenanceApi() {
  const api = hostGlobal()?.api
  if (!api) throw new Error('HOST_UNAVAILABLE')
  return api
}

function hostError(value: unknown): never {
  const error = (value as { error?: { code?: string; message?: string } })?.error
  throw new Error(error?.code || error?.message || 'HOST_MAINTENANCE_FAILED')
}

function toOperationRef(value: unknown): MaintenanceOperationRef {
  const raw = value as {
    request_id?: string
    operation_id?: string
    generation?: number
  }
  if (!raw?.request_id || !raw.operation_id || typeof raw.generation !== 'number') {
    hostError(value)
  }
  return {
    requestId: raw.request_id,
    operationId: raw.operation_id,
    generation: raw.generation,
  }
}

function optionalCount(value: unknown): number | undefined {
  return typeof value === 'number' &&
    Number.isFinite(value) &&
    value >= 0 &&
    Number.isSafeInteger(value)
    ? value
    : undefined
}

function safeWarningKeys(value: unknown): string[] | undefined {
  if (!Array.isArray(value)) return undefined
  const result: string[] = []
  for (const item of value.slice(0, 32)) {
    if (
      typeof item === 'string' &&
      /^[a-z][a-z0-9_]{0,63}$/.test(item) &&
      !result.includes(item)
    ) {
      result.push(item)
      if (result.length >= 16) break
    }
  }
  return result
}

function safeBridgeErrorCode(value: unknown): string {
  return typeof value === 'string' && /^[A-Z][A-Z0-9_]{1,79}$/.test(value)
    ? value
    : 'WORKBENCH_ACTION_FAILED'
}

function toPreview(raw: Record<string, unknown>): RestorePreviewView {
  const rawCounts =
    raw.counts && typeof raw.counts === 'object' && !Array.isArray(raw.counts)
      ? (raw.counts as Record<string, unknown>)
      : {}
  const counts: RestorePreviewView['counts'] = {}
  const plans = optionalCount(rawCounts.daily_plans)
  if (plans !== undefined) counts.plans = plans
  const observations = optionalCount(rawCounts.observations)
  if (observations !== undefined) counts.observations = observations
  const photos = optionalCount(rawCounts.assets)
  if (photos !== undefined) counts.photos = photos
  const listeningRecords = optionalCount(rawCounts.listening_records)
  if (listeningRecords !== undefined) counts.listeningRecords = listeningRecords
  const listeningPhotos = optionalCount(rawCounts.listening_assets)
  if (listeningPhotos !== undefined) counts.listeningPhotos = listeningPhotos
  const others = optionalCount(rawCounts.others)
  if (others !== undefined) counts.others = others
  const configured =
    typeof raw.credential_configured === 'boolean'
      ? raw.credential_configured
      : undefined
  const ready =
    typeof raw.credential_ready === 'boolean' ? raw.credential_ready : undefined
  const preview: RestorePreviewView = {
    displayName: typeof raw.package_name === 'string' ? raw.package_name : '',
    createdAt: typeof raw.created_at === 'string' ? raw.created_at : '',
    appVersion: typeof raw.app_version === 'string' ? raw.app_version : '',
    formatVersion: 1,
    dbRevision: typeof raw.source_revision === 'string' ? raw.source_revision : '',
    confirmationToken: typeof raw.preview_id === 'string' ? raw.preview_id : '',
    profileLabel:
      typeof raw.profile_name === 'string' && raw.profile_name
        ? raw.profile_name
        : undefined,
    classLabel:
      typeof raw.class_name === 'string' && raw.class_name
        ? raw.class_name
        : undefined,
    termLabel: Array.isArray(raw.term_names)
      ? raw.term_names.map(String).join('、') || undefined
      : undefined,
    counts,
    credentialAvailability:
      ready === true
        ? 'available'
        : configured === true
          ? 'needs_reentry'
          : 'unknown',
    credentialPortable: raw.credential_portable === true,
  }
  if (typeof raw.profile_present === 'boolean') {
    preview.profilePresent = raw.profile_present
  }
  if (typeof raw.source_revision === 'string') {
    preview.sourceRevision = raw.source_revision
  }
  if (typeof raw.target_revision === 'string') {
    preview.targetRevision = raw.target_revision
  }
  if (configured !== undefined) preview.credentialConfigured = configured
  if (ready !== undefined) preview.credentialReady = ready
  const warnings = safeWarningKeys(raw.warnings)
  if (warnings !== undefined) preview.warnings = warnings
  return preview
}

function toStatus(raw: Record<string, unknown>): MaintenanceStatus {
  const progress = raw.progress as Record<string, unknown> | undefined
  const preview = raw.preview as Record<string, unknown> | undefined
  const protection = raw.protection as { display_text?: string } | undefined
  const error = raw.error as Record<string, unknown> | undefined
  const selection = raw.selection as Record<string, unknown> | undefined
  const status: MaintenanceStatus = {
    requestId: String(raw.request_id ?? ''),
    operationId: raw.operation_id ? String(raw.operation_id) : null,
    generation: Number(raw.generation ?? 0),
    kind: raw.kind === 'restore' ? 'restore' : 'backup',
    phase: String(raw.phase ?? 'idle') as MaintenanceStatus['phase'],
    progress: progress
      ? {
          stage: String(progress.stage ?? ''),
          message: progress.message ? String(progress.message) : undefined,
          done: typeof progress.done === 'number' ? progress.done : undefined,
          total: typeof progress.total === 'number' ? progress.total : undefined,
          indeterminate: progress.indeterminate === true,
        }
      : undefined,
    preview: preview ? toPreview(preview) : undefined,
    // WebDAV download hand-off: the same opaque selection shape used by the
    // native local chooser, with no path or credential.
    selection: selection?.selection_id
      ? {
          selectionId: String(selection.selection_id),
          displayName: String(selection.display_name ?? ''),
          encrypted: selection.encrypted !== false,
        }
      : undefined,
    protection: protection?.display_text
      ? { displayText: String(protection.display_text) }
      : undefined,
    error: error
      ? {
          code: String(error.code ?? 'MAINTENANCE_FAILED'),
          message: String(error.message ?? '维护操作失败'),
          committed: error.committed === true,
          nextAction: String(error.next_action ?? 'retry') as never,
        }
      : undefined,
    cancelRequested: raw.cancel_requested === true,
    stale: raw.stale === true,
    reopened: raw.reopened === true,
  }
  const warnings = safeWarningKeys(raw.warnings)
  if (warnings !== undefined) status.warnings = warnings
  return status
}

function lookupPayload(ref: MaintenanceLookupRef): Record<string, unknown> {
  return 'operationId' in ref
    ? { operation_id: ref.operationId, generation: ref.generation }
    : { request_id: ref.requestId }
}

export function createBackupRestoreHost(): BackupRestoreHost {
  return {
    async getStartupMaintenanceState() {
      const api = hostGlobal()?.api
      if (!api || typeof api.get_startup_maintenance_state !== 'function') {
        return { state: 'ready' as const }
      }
      return api.get_startup_maintenance_state()
    },
    async chooseBackupTarget() {
      const api = maintenanceApi()
      if (typeof api.choose_backup_target !== 'function') {
        throw new Error('HOST_MAINTENANCE_UNAVAILABLE')
      }
      const result = await api.choose_backup_target()
      if ('error' in result) hostError(result)
      if (result.ok === false) return { ok: false, canceled: true }
      const target: BackupTargetSelection = {
        targetId: result.target.target_id,
        displayName: result.target.display_name,
      }
      return { ok: true, target }
    },
    async chooseRestoreSource() {
      const api = maintenanceApi()
      if (typeof api.choose_restore_source !== 'function') {
        throw new Error('HOST_MAINTENANCE_UNAVAILABLE')
      }
      const result = await api.choose_restore_source()
      if ('error' in result) hostError(result)
      if (result.ok === false) return { ok: false, canceled: true }
      const selection: RestoreSelection = {
        selectionId: result.selection.selection_id,
        displayName: result.selection.display_name,
        encrypted: result.selection.encrypted,
      }
      return { ok: true, selection }
    },
    async startBackup(input) {
      const api = maintenanceApi()
      if (typeof api.start_backup !== 'function') throw new Error('HOST_MAINTENANCE_UNAVAILABLE')
      const result = await api.start_backup({
        request_id: input.requestId,
        target_id: input.targetId,
        password: input.password,
        explicit_plaintext: input.explicitPlaintext,
        // Opt-in only: the key is never attached unless explicitly chosen, so
        // an omitted/default request keeps the historical payload exactly.
        ...(input.includeAiConfig === true ? { include_ai_config: true } : {}),
      })
      return toOperationRef(result)
    },
    async startRestoreVerify(input) {
      const api = maintenanceApi()
      if (typeof api.start_restore_verify !== 'function') throw new Error('HOST_MAINTENANCE_UNAVAILABLE')
      const result = await api.start_restore_verify({
        request_id: input.requestId,
        selection_id: input.selectionId,
        password: input.password,
      })
      return toOperationRef(result)
    },
    async confirmRestore(input) {
      const api = maintenanceApi()
      if (typeof api.confirm_restore !== 'function') throw new Error('HOST_MAINTENANCE_UNAVAILABLE')
      const result = await api.confirm_restore({
        request_id: input.requestId,
        operation_id: input.operationId,
        generation: input.generation,
        confirmation_token: input.confirmationToken,
      })
      return toOperationRef(result)
    },
    async queryMaintenance(input) {
      const api = hostGlobal()?.api
      if (!api || typeof api.query_maintenance !== 'function') {
        return { state: 'unavailable' }
      }
      const result = await api.query_maintenance(lookupPayload(input))
      if (result.state === 'found') {
        return {
          state: 'found',
          status: toStatus(result.status as unknown as Record<string, unknown>),
        }
      }
      return result.state === 'unknown'
        ? { state: 'unknown' }
        : { state: 'unavailable' }
    },
    async cancelMaintenance(input) {
      const api = hostGlobal()?.api
      if (!api || typeof api.cancel_maintenance !== 'function') {
        return { accepted: false, state: 'unknown' }
      }
      return api.cancel_maintenance(lookupPayload(input))
    },
    async getBackupContinuityStatus() {
      const api = hostGlobal()?.api
      const read =
        api && typeof api.get_backup_continuity_status === 'function'
          ? api.get_backup_continuity_status
          : api && typeof api.get_continuity_status === 'function'
            ? api.get_continuity_status
            : null
      if (!read) {
        return {
          available: false,
          state: 'unavailable',
          reasons: ['CONTINUITY_BRIDGE_UNAVAILABLE'],
        }
      }
      return await read.call(api)
    },
    async getBackupWorkbenchStatus() {
      const api = hostGlobal()?.api
      if (!api || typeof api.get_backup_workbench_status !== 'function') {
        return {
          available: false,
          main_status: 'unavailable',
          main_detail: '当前宿主尚未提供新的工作台状态。',
          error: { code: 'HOST_CORE_UNAVAILABLE', message: '当前宿主尚未提供新的工作台状态。' },
        }
      }
      return await api.get_backup_workbench_status()
    },
    async setBackupWorkbenchUnsavedInput(input) {
      const api = hostGlobal()?.api
      if (!api || typeof api.set_backup_workbench_unsaved_input !== 'function') {
        return { ok: false, error: { code: 'BRIDGE_NOT_READY', message: '页面尚未完成桥接握手' } }
      }
      return await api.set_backup_workbench_unsaved_input({
        seq: input.seq,
        unsaved_input: input.unsavedInput === true,
        page_ticket: input.pageTicket,
      })
    },
    async startBackupWorkbenchCheck() {
      const api = hostGlobal()?.api
      if (!api || typeof api.start_backup_workbench_check !== 'function') {
        return { ok: false, error: { code: 'BRIDGE_NOT_READY', message: '页面尚未完成桥接握手' } }
      }
      return await api.start_backup_workbench_check({})
    },
    async confirmBackupWorkbenchTargetConsent(input) {
      const api = hostGlobal()?.api
      if (!api || typeof api.confirm_backup_workbench_target_consent !== 'function') {
        return { ok: false, error: { code: 'BRIDGE_NOT_READY', message: '页面尚未完成桥接握手' } }
      }
      return await api.confirm_backup_workbench_target_consent({
        confirmed: true,
        binding: input.binding,
      })
    },
    async confirmBackupWorkbenchEmptyTargetRoot(input) {
      const api = hostGlobal()?.api
      if (!api || typeof api.confirm_backup_workbench_empty_target_root !== 'function') {
        return { ok: false, error: { code: 'BRIDGE_NOT_READY', message: '页面尚未完成桥接握手' } }
      }
      return await api.confirm_backup_workbench_empty_target_root({
        confirmed: true,
        binding: input.binding,
      })
    },
    async verifyBackupWorkbenchRemote(input) {
      const api = hostGlobal()?.api
      if (!api || typeof api.verify_backup_workbench_remote !== 'function') {
        return { ok: false, error: { code: 'BRIDGE_NOT_READY' } }
      }
      if (
        !input ||
        typeof input.binding !== 'string' ||
        !input.binding
      ) {
        return { ok: false, error: { code: 'INVALID_PAYLOAD' } }
      }
      const payload: { binding: string; password?: string } = {
        binding: input.binding,
      }
      if (typeof input.password === 'string' && input.password.length > 0) {
        payload.password = input.password
      }
      let raw: unknown
      try {
        raw = await api.verify_backup_workbench_remote(payload)
      } catch {
        return { ok: false, error: { code: 'WORKBENCH_ACTION_FAILED' } }
      }
      if (!raw || typeof raw !== 'object' || Array.isArray(raw)) {
        return { ok: false, error: { code: 'WORKBENCH_ACTION_FAILED' } }
      }
      const record = raw as Record<string, unknown>
      if (record.error !== undefined && record.error !== null) {
        const error = record.error
        return {
          ok: false,
          error: {
            code:
              error && typeof error === 'object' && !Array.isArray(error)
                ? safeBridgeErrorCode((error as Record<string, unknown>).code)
                : 'WORKBENCH_ACTION_FAILED',
          },
        }
      }
      if (record.ok !== true) {
        return { ok: false, error: { code: 'WORKBENCH_ACTION_FAILED' } }
      }
      const allowed = new Set([
        'successor',
        'reviewed',
        'password_required',
        'pending',
      ])
      const state =
        typeof record.state === 'string' && allowed.has(record.state)
          ? record.state
          : 'pending'
      const passwordRequired =
        record.password_required === true || state === 'password_required'
      return {
        ok: true,
        verified: record.verified === true,
        state,
        password_required: passwordRequired,
      }
    },
    async startBackupWorkbenchContinuation(input) {
      const api = hostGlobal()?.api
      if (!api || typeof api.start_backup_workbench_continuation !== 'function') {
        return { ok: false, error: { code: 'BRIDGE_NOT_READY' } }
      }
      if (!input || typeof input.binding !== 'string' || !input.binding) {
        return { ok: false, error: { code: 'INVALID_PAYLOAD' } }
      }
      let raw: unknown
      try {
        raw = await api.start_backup_workbench_continuation({
          binding: input.binding,
        })
      } catch {
        return { ok: false, error: { code: 'WORKBENCH_ACTION_FAILED' } }
      }
      if (!raw || typeof raw !== 'object' || Array.isArray(raw)) {
        return { ok: false, error: { code: 'WORKBENCH_ACTION_FAILED' } }
      }
      const record = raw as Record<string, unknown>
      if (record.error !== undefined && record.error !== null) {
        const error = record.error
        return {
          ok: false,
          error: {
            code:
              error && typeof error === 'object' && !Array.isArray(error)
                ? safeBridgeErrorCode((error as Record<string, unknown>).code)
                : 'WORKBENCH_ACTION_FAILED',
          },
        }
      }
      if (record.ok !== true) {
        return { ok: false, error: { code: 'WORKBENCH_ACTION_FAILED' } }
      }
      const requestId = record.request_id
      const operationId = record.operation_id
      const generation = record.generation
      if (
        typeof requestId !== 'string' ||
        !requestId ||
        typeof operationId !== 'string' ||
        !operationId ||
        typeof generation !== 'number' ||
        !Number.isSafeInteger(generation) ||
        generation <= 0
      ) {
        return { ok: false, error: { code: 'WORKBENCH_ACTION_FAILED' } }
      }
      return {
        ok: true,
        ref: { requestId, operationId, generation },
      }
    },
  }
}


// ---------------------------------------------------------------------------
// Parameter-free local update storage endpoints (old hosts degrade gracefully)
// ---------------------------------------------------------------------------

export async function getUpdateStorageStats(): Promise<UpdateStorageResult> {
  const api = hostGlobal()?.api
  if (!api || typeof api.get_update_storage_stats !== 'function') {
    return {
      ok: false,
      available: false,
      busy: false,
      failed: false,
      reason: 'UPDATE_STORAGE_UNAVAILABLE',
      summary: null,
    }
  }
  try {
    return (await api.get_update_storage_stats()) as UpdateStorageResult
  } catch {
    return {
      ok: false,
      available: true,
      busy: false,
      failed: true,
      reason: 'UPDATE_STORAGE_FAILED',
      summary: null,
    }
  }
}

export async function cleanupUpdateStorage(): Promise<UpdateStorageResult> {
  const api = hostGlobal()?.api
  if (!api || typeof api.cleanup_update_storage !== 'function') {
    return {
      ok: false,
      available: false,
      busy: false,
      failed: false,
      reason: 'UPDATE_STORAGE_UNAVAILABLE',
      summary: null,
    }
  }
  try {
    return (await api.cleanup_update_storage()) as UpdateStorageResult
  } catch {
    return {
      ok: false,
      available: true,
      busy: false,
      failed: true,
      reason: 'UPDATE_STORAGE_FAILED',
      summary: null,
    }
  }
}
