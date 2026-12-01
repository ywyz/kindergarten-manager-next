/**
 * Typed client for the in-app online feedback entry.
 *
 * The panel only talks to the same-origin local API; the teacher-typed
 * content, the optional contact and the receipt live in panel memory (never
 * in browser storage or a URL).  The application version is filled in by the
 * local backend, not by this module.  Since 2026-11-24 no feedback code is
 * sent (the field exists upstream only for already-released clients), and a
 * submission may attach the recent local diagnostics events — the same
 * bounded, fixed-shape window this client reads from the local API.
 */

import { apiGet, apiPost } from './client'

export interface FeedbackStatus {
  configured: boolean
  app_version: string
  message: string | null
}

/** One fixed-shape diagnostic event (strict: four fixed fields only). */
export interface FeedbackDiagnosticsEvent {
  event_type: 'export_word' | 'local_backup' | 'webdav_backup' | 'webdav_download' | 'webdav_restore' | 'local_restore' | 'update_check' | 'update_download' | 'save_daily_plan' | 'save_weekly_plan' | 'save_observation' | 'save_listening' | 'save_curriculum'
  time: string
  result: 'ok' | 'canceled' | 'failed' | 'unknown'
  error_code: string | null
}

/** The bounded recent window the panel may attach (newest first). */
export interface FeedbackDiagnosticsSnapshot {
  events: FeedbackDiagnosticsEvent[]
}

export interface FeedbackSubmissionInput {
  request_id: string
  content: string
  contact: string | null
  /** Attached only when the teacher kept the attach choice on a non-empty window. */
  diagnostics?: FeedbackDiagnosticsEvent[]
}

export interface FeedbackReceipt {
  submission_id: string
  request_id: string
  received_at: string
  replayed: boolean
}

/**
 * One entry of this desktop's own submission history.  ``delivery_state`` is
 * ``pending`` (frozen but not confirmed), ``confirmed`` (the service answered)
 * or ``result_unknown`` (a send whose outcome is unknown — the receipt is kept
 * so a retry resolves the original).  ``status``/``admin_reply`` are the last
 * known server values and survive an offline reopen.
 */
export interface FeedbackHistoryItem {
  request_id: string
  content: string
  contact: string | null
  app_version: string | null
  status: 'new' | 'processing' | 'resolved' | null
  admin_reply: string | null
  replied_at: string | null
  created_at: string
  delivery_state: 'pending' | 'confirmed' | 'result_unknown'
}

export interface FeedbackHistorySnapshot {
  items: FeedbackHistoryItem[]
}

export function getFeedbackStatus(): Promise<FeedbackStatus> {
  return apiGet<FeedbackStatus>('/api/local/feedback/status')
}

export function getFeedbackDiagnosticsEvents(): Promise<FeedbackDiagnosticsSnapshot> {
  return apiGet<FeedbackDiagnosticsSnapshot>('/api/local/feedback/diagnostics-events')
}

export function submitFeedback(
  input: FeedbackSubmissionInput,
): Promise<FeedbackReceipt> {
  return apiPost<FeedbackReceipt>('/api/local/feedback/submissions', input)
}

/** The teacher's own submissions and last known replies (offline-safe). */
export function getFeedbackHistory(): Promise<FeedbackHistorySnapshot> {
  return apiGet<FeedbackHistorySnapshot>('/api/local/feedback/history')
}

/**
 * Refresh one submission's reply by presenting its private receipt.  The
 * receipt never leaves the local backend; this module only names the request.
 */
export function refreshFeedbackReply(
  requestId: string,
): Promise<FeedbackHistoryItem> {
  return apiPost<FeedbackHistoryItem>(
    `/api/local/feedback/history/${encodeURIComponent(requestId)}/refresh`,
    {},
  )
}
