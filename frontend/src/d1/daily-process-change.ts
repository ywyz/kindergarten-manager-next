/**
 * Daily-plan adapt-result metadata (2026-12-09).
 *
 * New candidates store the merged final process in ``group_activity.process``
 * plus a top-level ``process_change`` operation/index. Legacy candidates keep
 * only the old ``process`` field and no metadata, so both shapes are read here
 * without changing the generic AI helper module's dependency surface.
 */
import { parseProcessChange, type ProcessChangeMeta } from './process-compare'

function asRecord(value: unknown): Record<string, unknown> {
  return value && typeof value === 'object' && !Array.isArray(value)
    ? (value as Record<string, unknown>)
    : {}
}

/** New adapt candidates expose top-level change metadata; old ones do not. */
export function candidateProcessChange(
  candidate: {
    raw_candidate?: Record<string, unknown>
    process_change?: unknown
  } | null | undefined,
): ProcessChangeMeta | null {
  if (!candidate) return null
  return (
    parseProcessChange(candidate.raw_candidate?.process_change)
    ?? parseProcessChange(candidate.process_change)
  )
}

/** Process text from an adoption preview before/after object. */
export function previewProcessText(
  section: Record<string, unknown> | null | undefined,
): string | null {
  if (!section) return null
  const direct = section.process
  if (typeof direct === 'string') return direct
  const targeted = section['group_activity.process']
  if (typeof targeted === 'string') return targeted
  const group = section.group_activity
  if (typeof group === 'string') return group
  const record = asRecord(group)
  return typeof record.process === 'string' ? record.process : null
}
