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

/**
 * The current paid daily tasks keep top-level contract_version at 2. The only
 * real marker for the new adaptation rule is the task dependency
 * ``adapt_protocol = stage_v3`` (paired with ``adapt_source_revision = 5``).
 * stage_v2 or an absent marker keeps the historical readable behavior.
 */
export function candidateAdaptProtocol(candidate: {
  source?: {
    dependencies?: Record<string, unknown> | null
  } | null
} | null | undefined): 'stage_v3' | 'stage_v2' | '' {
  const protocol = candidate?.source?.dependencies?.adapt_protocol
  if (protocol === 'stage_v3') return 'stage_v3'
  if (protocol === 'stage_v2') return 'stage_v2'
  return ''
}

export function adaptUsesNewRule(candidate: {
  source?: {
    dependencies?: Record<string, unknown> | null
  } | null
} | null | undefined): boolean {
  return candidateAdaptProtocol(candidate) === 'stage_v3'
}

/**
 * The frozen split baseline a candidate is checked against. New adapt tasks
 * carry it in ``split_baseline.group_activity_process``; the pre-adoption
 * split chain carries ``source_split_candidate_process``. The model input
 * process is deliberately not substituted here; without a frozen baseline the
 * server remains the authority.
 */
export function candidateAdaptBaseline(candidate: {
  source?: {
    source_excerpt?: Record<string, unknown> | null
  } | null
} | null | undefined): string {
  const excerpt = asRecord(candidate?.source?.source_excerpt)
  const baseline = asRecord(excerpt.split_baseline)
  const candidates = [
    baseline.group_activity_process,
    excerpt.source_split_candidate_process,
  ]
  for (const value of candidates) {
    if (typeof value === 'string' && value.trim() !== '') return value
  }
  return ''
}

/** The process the model actually received for this adapt request. This is
 * the redline source, not the frozen split baseline used for completion. */
export function candidateAdaptInputProcess(candidate: {
  source?: {
    source_excerpt?: Record<string, unknown> | null
  } | null
} | null | undefined): string {
  const excerpt = asRecord(candidate?.source?.source_excerpt)
  return typeof excerpt.process === 'string' ? excerpt.process : ''
}

/** Compare line endings and outer whitespace only; semantic teaching changes
 * stay with the server, never a client-side NLP guess. */
export function sameAdaptProcess(left: string, right: string): boolean {
  return left.replace(/\r\n?/g, '\n').trim()
    === right.replace(/\r\n?/g, '\n').trim()
}

/**
 * True only when a stage_v3 candidate's current process is still exactly the
 * frozen split baseline. This catches ``no_change``, a copied baseline, and a
 * teacher who changed the suggestion back to the baseline. Formatting-only
 * semantic validation remains the server's responsibility.
 */
export function adaptRequirementUnmet(
  process: string,
  baseline: string,
): boolean {
  if (baseline.trim() === '' || process.trim() === '') return false
  return sameAdaptProcess(process, baseline)
}