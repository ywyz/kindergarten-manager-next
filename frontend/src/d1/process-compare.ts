/**
 * #21 process-step alignment for the age-adjustment preview.
 *
 * The backend returns the whole before/after process text. This module
 * splits numbered steps (or unnumbered paragraphs) and aligns them by
 * content, so a renumber caused by an insertion never marks every later
 * unchanged step as modified. Teacher speech, original characters and
 * internal newlines are preserved verbatim in each row.
 */

export type ProcessChange = 'unchanged' | 'modified' | 'added' | 'removed'

export type ProcessTargetMode = 'modify' | 'insert'

export interface ProcessTarget {
  mode: ProcessTargetMode
  /** First-level unit number from 1; insert also accepts 0 for "before the first". */
  index: number
}

export interface ProcessUnit {
  index: number
  number: string
  title: string
  body: string
  raw: string
  start: number
  end: number
}

export interface ProcessRevisionInstruction {
  target: ProcessTarget
  requirement: string
}

export interface ProcessStep {
  number: string | null
  body: string
  raw: string
}

export type ProcessChangeOperation = 'no_change' | 'replace' | 'insert'

export interface ProcessChangeMeta {
  operation: ProcessChangeOperation
  /** 1-based first-level unit index for replace. */
  stepIndex: number | null
  /** 0-based insertion anchor for insert; 0 means before the first unit. */
  afterStepIndex: number | null
}

export interface ProcessCompareRow {
  key: string
  label: string
  before: string | null
  after: string | null
  beforeNumber: string | null
  afterNumber: string | null
  change: ProcessChange
}

const PROCESS_NUMBER = '[0-9一二三四五六七八九十百]{1,4}'
const NUMBER_RE = new RegExp(
  `^[ \\t\\u3000]*(?:[（(]${PROCESS_NUMBER}[)）]|${PROCESS_NUMBER}(?:[、)）]|[.．](?!\\d)))[ \\t\\u3000]*`,
)
const NUMBER_STRICT_RE = new RegExp(
  `^[ \\t\\u3000]*(?:[（(](${PROCESS_NUMBER})[)）]|(${PROCESS_NUMBER})(?:[、)）]|[.．](?!\\d)))[ \\t\\u3000]*`,
)

function numbered(line: string): string | null {
  const match = NUMBER_STRICT_RE.exec(line)
  return match ? (match[1] ?? match[2] ?? null) : null
}

function trimBlankEdges(text: string): string {
  return text.replace(/^\n+|\n+$/g, '').trimEnd()
}
export function splitProcessSteps(text: string): ProcessStep[] {
  if (!text || !text.trim()) return []
  const lines = text.replace(/\r\n?/g, '\n').split('\n')
  const starts: { index: number; number: string }[] = []
  lines.forEach((line, index) => {
    const number = numbered(line)
    if (number !== null) starts.push({ index, number })
  })
  if (starts.length === 0) return paragraphs(lines)
  const steps: ProcessStep[] = []
  if (starts[0].index > 0) {
    const raw = trimBlankEdges(lines.slice(0, starts[0].index).join('\n'))
    if (raw.trim()) steps.push({ number: null, body: raw.trim(), raw })
  }
  for (let i = 0; i < starts.length; i += 1) {
    const start = starts[i].index
    const end = i + 1 < starts.length ? starts[i + 1].index : lines.length
    const raw = trimBlankEdges(lines.slice(start, end).join('\n'))
    const body = raw.replace(NUMBER_RE, '').trim()
    steps.push({ number: starts[i].number, body, raw })
  }
  return steps
}

/**
 * Teacher-facing first-level process units for one explicit revision.
 *
 * A Chinese line-start ordinal (一、二、…) is always the first level; its inner
 * 1. / 2. / （1） lines remain children of that unit. Only when no Chinese
 * ordinal exists do same-level Arabic line-start numbers become the first
 * level. If neither exists, the whole non-empty process is one unit. Leading
 * unnumbered text before Arabic steps is not a selectable stage; text between
 * numbered steps belongs to the preceding step (usually 师：/幼：/小结).
 * This mirrors the backend process_stages contract for the same instruction.
 */
const CN_TOP_RE = /^[ \t\u3000]*([一二三四五六七八九十百]+)(?:[、)）]|[.．](?!\d))[ \t\u3000]*/
const AR_TOP_RE = /^[ \t\u3000]*(\d{1,3})(?:[.．](?!\d)|[、)）])[ \t\u3000]*/

interface ProcessLine {
  line: string
  start: number
  end: number
}

function processLines(text: string): ProcessLine[] {
  const lines: ProcessLine[] = []
  let start = 0
  while (start <= text.length) {
    const newline = text.indexOf('\n', start)
    const end = newline < 0 ? text.length : newline
    lines.push({ line: text.slice(start, end), start, end })
    if (newline < 0) break
    start = newline + 1
  }
  return lines
}

function processUnit(
  text: string,
  start: number,
  end: number,
  number: string,
  index: number,
): ProcessUnit | null {
  const raw = text.slice(start, end).replace(/^\n+|\n+$/g, '').trimEnd()
  if (!raw.trim()) return null
  const withoutNumber = CN_TOP_RE.test(raw)
    ? raw.replace(CN_TOP_RE, '')
    : raw.replace(AR_TOP_RE, '')
  const body = withoutNumber.trim()
  if (!body) return null
  const title = body.split('\n').map((line) => line.trim()).find((line) => line !== '') ?? ''
  return { index, number, title, body, raw, start, end }
}

export function splitProcessUnits(text: string): ProcessUnit[] {
  if (!text || !text.trim()) return []
  const lines = processLines(text)
  const chinese = lines
    .map((line) => ({ ...line, match: CN_TOP_RE.exec(line.line) }))
    .filter((line) => line.match !== null)
  const units: ProcessUnit[] = []
  const push = (start: number, end: number, number: string): void => {
    const unit = processUnit(text, start, end, number, units.length + 1)
    if (unit) units.push(unit)
  }
  if (chinese.length > 0) {
    chinese.forEach((line, position) => {
      const end = position + 1 < chinese.length ? chinese[position + 1].start : text.length
      push(line.start, end, line.match?.[1] ?? '')
    })
    return units
  }
  const arabic = lines
    .map((line) => ({ ...line, match: AR_TOP_RE.exec(line.line) }))
    .filter((line) => line.match !== null)
  if (arabic.length === 0) {
    const unit = processUnit(text, 0, text.length, '', 1)
    return unit ? [unit] : []
  }
  arabic.forEach((line, position) => {
    const end = position + 1 < arabic.length ? arabic[position + 1].start : text.length
    push(line.start, end, line.match?.[1] ?? '')
  })
  return units
}

export function processUnitLabel(unit: ProcessUnit): string {
  const title = unit.title.trim()
  return title ? `第 ${unit.index} 环节：${title}` : `第 ${unit.index} 环节`
}

/** Relocate a previously selected unit by its exact body in the current units. */
export function matchProcessUnitIndex(units: ProcessUnit[], anchor: string): number | null {
  const needle = normalize(anchor)
  if (!needle) return null
  const matches = units.filter(
    (unit) => normalize(unit.raw) === needle || normalize(unit.body) === needle,
  )
  return matches.length === 1 ? matches[0].index : null
}

const PROCESS_TARGET_PREFIX_RE = /^[ \t\u3000]*【[ \t\u3000]*(修改|新增)[ \t\u3000]*环节[ \t\u3000]*[:：][ \t\u3000]*(\d{1,3})[ \t\u3000]*】[ \t\u3000]*/

export function buildProcessRevisionInstruction(
  target: ProcessTarget | null | undefined,
  requirement: string,
): string {
  const text = requirement.trim()
  if (!target) return text
  const mode = target.mode === 'insert' ? '新增' : '修改'
  const index = Number.isFinite(target.index) ? Math.trunc(target.index) : 0
  if (target.mode === 'modify' && index < 1) return text
  return `【${mode}环节:${Math.max(0, index)}】${text}`
}

export function parseProcessRevisionInstruction(
  value: string,
): ProcessRevisionInstruction | null {
  const match = PROCESS_TARGET_PREFIX_RE.exec(value)
  if (!match) return null
  const index = Number(match[2])
  const mode: ProcessTargetMode = match[1] === '新增' ? 'insert' : 'modify'
  if (!Number.isInteger(index) || index < 0 || (mode === 'modify' && index < 1)) {
    return null
  }
  return {
    target: { mode, index },
    requirement: value.slice(match[0].length).trim(),
  }
}

function paragraphs(lines: string[]): ProcessStep[] {
  const blocks: string[] = []
  let current: string[] = []
  for (const line of lines) {
    if (line.trim() === '') {
      if (current.length) { blocks.push(current.join('\n').trim()); current = [] }
    } else current.push(line)
  }
  if (current.length) blocks.push(current.join('\n').trim())
  return blocks
    .filter((block) => block !== '')
    .map((raw) => ({ number: null, body: raw.trim(), raw }))
}

function normalize(text: string): string {
  return text.replace(/\s+/g, ' ').trim()
}

function bigrams(text: string): string[] {
  const out: string[] = []
  for (let i = 0; i + 1 < text.length; i += 1) out.push(text.slice(i, i + 2))
  return out
}

function similarity(left: string, right: string): number {
  const a = normalize(left)
  const b = normalize(right)
  if (a === b) return 1
  if (!a || !b) return 0
  if (a.length < 2 || b.length < 2) return 0
  const counts = new Map<string, number>()
  for (const gram of bigrams(a)) counts.set(gram, (counts.get(gram) ?? 0) + 1)
  let overlap = 0
  for (const gram of bigrams(b)) {
    const count = counts.get(gram) ?? 0
    if (count > 0) { overlap += 1; counts.set(gram, count - 1) }
  }
  return (2 * overlap) / (bigrams(a).length + bigrams(b).length)
}

const INSERT_COST = 0.6
const DELETE_COST = 0.6
const MIN_SIMILARITY = 0.45
/** A stable step title (its first body line) outranks raw similarity. */
function stepTitle(step: ProcessStep): string {
  return normalize(step.body.split('\n')[0] ?? '')
}

function pairCost(before: ProcessStep, after: ProcessStep): number {
  const sim = similarity(before.body, after.body)
  if (sim === 1) return 0
  const left = stepTitle(before)
  const right = stepTitle(after)
  if (left !== '' && left === right) return Math.min(1 - sim, 0.3)
  if (sim >= MIN_SIMILARITY) return 1 - sim
  return Infinity
}

export function alignProcess(beforeText: string, afterText: string): ProcessCompareRow[] {
  const before = splitProcessSteps(beforeText)
  const after = splitProcessSteps(afterText)
  if (before.length === 0 && after.length === 0) return []
  const n = before.length
  const m = after.length
  const dp: number[][] = Array.from({ length: n + 1 }, () => Array(m + 1).fill(Infinity))
  const back: string[][] = Array.from({ length: n + 1 }, () => Array(m + 1).fill(''))
  dp[0][0] = 0
  for (let i = 0; i <= n; i += 1) {
    for (let j = 0; j <= m; j += 1) {
      const base = dp[i][j]
      if (!Number.isFinite(base)) continue
      if (i < n && j < m) {
        const extra = pairCost(before[i], after[j])
        if (Number.isFinite(extra)) {
          const cost = base + extra
          if (cost < dp[i + 1][j + 1]) { dp[i + 1][j + 1] = cost; back[i + 1][j + 1] = 'pair' }
        }
      }
      if (i < n && base + DELETE_COST < dp[i + 1][j]) { dp[i + 1][j] = base + DELETE_COST; back[i + 1][j] = 'del' }
      if (j < m && base + INSERT_COST < dp[i][j + 1]) { dp[i][j + 1] = base + INSERT_COST; back[i][j + 1] = 'ins' }
    }
  }
  const picks: { before: ProcessStep | null; after: ProcessStep | null; change: ProcessChange }[] = []
  let i = n
  let j = m
  while (i > 0 || j > 0) {
    const move = back[i][j]
    if (move === 'pair' && i > 0 && j > 0) {
      const b = before[i - 1]
      const a = after[j - 1]
      picks.push({ before: b, after: a, change: normalize(b.body) === normalize(a.body) ? 'unchanged' : 'modified' })
      i -= 1
      j -= 1
    } else if (move === 'del' && i > 0) {
      picks.push({ before: before[i - 1], after: null, change: 'removed' })
      i -= 1
    } else if (move === 'ins' && j > 0) {
      picks.push({ before: null, after: after[j - 1], change: 'added' })
      j -= 1
    } else {
      if (i > 0) { picks.push({ before: before[i - 1], after: null, change: 'removed' }); i -= 1 }
      else if (j > 0) { picks.push({ before: null, after: after[j - 1], change: 'added' }); j -= 1 }
    }
  }
  picks.reverse()
  if (
    before.length === 1 && after.length === 1 &&
    before[0].number === null && after[0].number === null
  ) {
    return [{
      key: 'row-1',
      label: '段落 1',
      before: before[0].raw,
      after: after[0].raw,
      beforeNumber: null,
      afterNumber: null,
      change: normalize(before[0].body) === normalize(after[0].body) ? 'unchanged' : 'modified',
    }]
  }
  return picks.map((pick, index) => ({
    key: `row-${index + 1}`,
    label: labelFor(pick.before, pick.after, index),
    before: pick.before?.raw ?? null,
    after: pick.after?.raw ?? null,
    beforeNumber: pick.before?.number ?? null,
    afterNumber: pick.after?.number ?? null,
    change: pick.change,
  }))
}

function labelFor(before: ProcessStep | null, after: ProcessStep | null, index: number): string {
  const number = after?.number ?? before?.number ?? null
  return number ? `环节 ${number}` : `段落 ${index + 1}`
}

export interface DiffSegment {
  text: string
  changed: boolean
}

interface DiffToken {
  text: string
}

function diffTokens(text: string): DiffToken[] {
  // Chinese text has no spaces, so code points are the useful token; Latin
  // words and existing whitespace stay together for readable inline changes.
  return (text.match(/[A-Za-z0-9]+|\s+|[\s\S]/gu) ?? []).map((part) => ({ text: part }))
}

type DiffOpKind = 'equal' | 'del' | 'ins'

interface DiffOp {
  kind: DiffOpKind
  text: string
}

/** Keep exact text while splitting at newlines; the newline stays with its line. */
function splitDiffLines(text: string): string[] {
  return text.match(/[^\n]*\n|[^\n]+$/g) ?? []
}

/**
 * Standard forward Myers diff over a bounded edit distance. The trace is only
 * kept for the visited diagonals, so memory stays bounded for isolated edits
 * instead of allocating a full before×after matrix.
 */
function myersOps(left: string[], right: string[], maxD: number): DiffOp[] | null {
  const n = left.length
  const m = right.length
  if (n === 0) return right.map((text) => ({ kind: 'ins', text }))
  if (m === 0) return left.map((text) => ({ kind: 'del', text }))
  const limit = Math.min(n + m, maxD)
  const offset = limit + 1
  const v = new Int32Array(2 * limit + 3)
  const trace: Int32Array[] = []
  for (let d = 0; d <= limit; d += 1) {
    trace.push(v.slice())
    for (let k = -d; k <= d; k += 2) {
      let x: number
      if (k === -d || (k !== d && v[offset + k - 1] < v[offset + k + 1])) {
        x = v[offset + k + 1]
      } else {
        x = v[offset + k - 1] + 1
      }
      let y = x - k
      while (x < n && y < m && left[x] === right[y]) {
        x += 1
        y += 1
      }
      v[offset + k] = x
      if (x >= n && y >= m) {
        return backtrackMyers(trace, left, right, d, offset)
      }
    }
  }
  return null
}

function backtrackMyers(
  trace: Int32Array[],
  left: string[],
  right: string[],
  finalD: number,
  offset: number,
): DiffOp[] {
  let x = left.length
  let y = right.length
  const reversed: DiffOp[] = []
  for (let d = finalD; d > 0; d -= 1) {
    const v = trace[d]
    const k = x - y
    const down = k === -d || (k !== d && v[offset + k - 1] < v[offset + k + 1])
    const prevK = down ? k + 1 : k - 1
    const prevX = v[offset + prevK]
    const prevY = prevX - prevK
    while (x > prevX && y > prevY) {
      x -= 1
      y -= 1
      reversed.push({ kind: 'equal', text: left[x] })
    }
    if (down) {
      y -= 1
      reversed.push({ kind: 'ins', text: right[y] })
    } else {
      x -= 1
      reversed.push({ kind: 'del', text: left[x] })
    }
  }
  while (x > 0 && y > 0) {
    x -= 1
    y -= 1
    reversed.push({ kind: 'equal', text: left[x] })
  }
  while (x > 0) {
    x -= 1
    reversed.push({ kind: 'del', text: left[x] })
  }
  while (y > 0) {
    y -= 1
    reversed.push({ kind: 'ins', text: right[y] })
  }
  return reversed.reverse()
}

const MAX_LCS_CELLS = 4_500_000
const MAX_TOKEN_MYERS_D = 1000
const MAX_LINE_MYERS_D = 600

/** Exact LCS on a bounded flat table; tie-breaks toward current-only inserts. */
function lcsOps(left: string[], right: string[]): DiffOp[] {
  const n = left.length
  const m = right.length
  const width = m + 1
  const dp = new Uint32Array((n + 1) * width)
  for (let i = n - 1; i >= 0; i -= 1) {
    const row = i * width
    const next = (i + 1) * width
    for (let j = m - 1; j >= 0; j -= 1) {
      dp[row + j] = left[i] === right[j]
        ? dp[next + j + 1] + 1
        : Math.max(dp[next + j], dp[row + j + 1])
    }
  }
  const ops: DiffOp[] = []
  let i = 0
  let j = 0
  while (i < n || j < m) {
    if (i < n && j < m && left[i] === right[j]) {
      ops.push({ kind: 'equal', text: left[i] })
      i += 1
      j += 1
    } else if (j < m && (i >= n || dp[i * width + j + 1] >= dp[(i + 1) * width + j])) {
      ops.push({ kind: 'ins', text: right[j] })
      j += 1
    } else {
      ops.push({ kind: 'del', text: left[i] })
      i += 1
    }
  }
  return ops
}

function appendOps(
  before: DiffSegment[],
  after: DiffSegment[],
  ops: DiffOp[],
): void {
  for (const op of ops) {
    if (op.kind === 'equal') {
      pushSegment(before, op.text, false)
      pushSegment(after, op.text, false)
    } else if (op.kind === 'del') {
      pushSegment(before, op.text, true)
    } else {
      pushSegment(after, op.text, true)
    }
  }
}

/**
 * Token diff for one changed line block. Common token prefix/suffix are cut
 * first, so long processes with one local edit only diff the small remainder.
 */
function tokenDiff(beforeText: string, afterText: string): { before: DiffSegment[]; after: DiffSegment[] } {
  if (beforeText === afterText) {
    if (beforeText === '') return { before: [], after: [] }
    return {
      before: [{ text: beforeText, changed: false }],
      after: [{ text: afterText, changed: false }],
    }
  }
  const left = diffTokens(beforeText)
  const right = diffTokens(afterText)
  const before: DiffSegment[] = []
  const after: DiffSegment[] = []
  let start = 0
  while (start < left.length && start < right.length && left[start].text === right[start].text) {
    start += 1
  }
  let endLeft = left.length
  let endRight = right.length
  while (endLeft > start && endRight > start && left[endLeft - 1].text === right[endRight - 1].text) {
    endLeft -= 1
    endRight -= 1
  }
  for (let i = 0; i < start; i += 1) {
    pushSegment(before, left[i].text, false)
    pushSegment(after, right[i].text, false)
  }
  const middleLeft = left.slice(start, endLeft).map((token) => token.text)
  const middleRight = right.slice(start, endRight).map((token) => token.text)
  let ops: DiffOp[] | null = null
  if (middleLeft.length === 0) {
    ops = middleRight.map((text) => ({ kind: 'ins', text }))
  } else if (middleRight.length === 0) {
    ops = middleLeft.map((text) => ({ kind: 'del', text }))
  } else if ((middleLeft.length + 1) * (middleRight.length + 1) <= MAX_LCS_CELLS) {
    ops = lcsOps(middleLeft, middleRight)
  } else {
    ops = myersOps(middleLeft, middleRight, MAX_TOKEN_MYERS_D)
  }
  if (!ops) {
    pushSegment(before, middleLeft.join(''), true)
    pushSegment(after, middleRight.join(''), true)
  } else {
    appendOps(before, after, ops)
  }
  for (let i = endLeft; i < left.length; i += 1) {
    pushSegment(before, left[i].text, false)
    pushSegment(after, right[endRight + (i - endLeft)].text, false)
  }
  return { before, after }
}

/**
 * Line anchors keep widely separated edits local: unchanged lines are emitted
 * as ordinary text and only changed line blocks go through tokenDiff.
 */
function diffByLines(
  beforeText: string,
  afterText: string,
): { before: DiffSegment[]; after: DiffSegment[] } {
  const left = splitDiffLines(beforeText)
  const right = splitDiffLines(afterText)
  const ops = myersOps(left, right, MAX_LINE_MYERS_D)
  if (!ops) return tokenDiff(beforeText, afterText)
  const before: DiffSegment[] = []
  const after: DiffSegment[] = []
  let index = 0
  while (index < ops.length) {
    if (ops[index].kind === 'equal') {
      pushSegment(before, ops[index].text, false)
      pushSegment(after, ops[index].text, false)
      index += 1
      continue
    }
    let hunkBefore = ''
    let hunkAfter = ''
    while (index < ops.length && ops[index].kind !== 'equal') {
      if (ops[index].kind === 'del') hunkBefore += ops[index].text
      else hunkAfter += ops[index].text
      index += 1
    }
    const hunk = tokenDiff(hunkBefore, hunkAfter)
    for (const segment of hunk.before) pushSegment(before, segment.text, segment.changed)
    for (const segment of hunk.after) pushSegment(after, segment.text, segment.changed)
  }
  return { before, after }
}

/**
 * Bounded inline character/word diff for a same-paragraph change. Equal text
 * is a direct fast path; long text trims common prefixes/suffixes and keeps
 * unchanged line anchors, so isolated edits never turn the whole current text
 * red. Fully dissimilar oversized blocks fall back to one changed block rather
 * than allocating an unbounded quadratic matrix.
 */
export function inlineDiff(
  before: string,
  after: string,
): { before: DiffSegment[]; after: DiffSegment[] } {
  if (before === after) {
    if (before === '') return { before: [], after: [] }
    return {
      before: [{ text: before, changed: false }],
      after: [{ text: after, changed: false }],
    }
  }
  return diffByLines(before, after)
}

/**
 * One-copy daily-process redline.
 *
 * The teacher sees the current process once. A changed or inserted step is red
 * as a whole row; unchanged rows stay normal even when their number moved.
 * Removed baseline rows are never rendered. Every byte of the current process
 * outside the changed rows is preserved, so blank lines, CRLF and inner
 * 师：/幼： dialogue look exactly like the saved candidate.
 */
export function processRedline(beforeText: string, afterText: string): DiffSegment[] {
  if (afterText === '') return []
  if (!beforeText.trim() || beforeText === afterText) {
    return [{ text: afterText, changed: false }]
  }
  const rows = alignProcess(beforeText, afterText)
  if (rows.length === 0) return [{ text: afterText, changed: false }]
  const segments: DiffSegment[] = []
  let cursor = 0
  let located = true
  const locate = (raw: string): { start: number; text: string } | null => {
    const variants = [raw]
    if (raw.includes('\n')) {
      variants.push(raw.replace(/\n/g, '\r\n'), raw.replace(/\n/g, '\r'))
    }
    for (const variant of variants) {
      const start = afterText.indexOf(variant, cursor)
      if (start >= 0) return { start, text: variant }
    }
    for (const variant of variants) {
      const start = afterText.indexOf(variant)
      if (start >= 0) return { start, text: variant }
    }
    return null
  }
  for (const row of rows) {
    if (row.after === null) continue
    const match = locate(row.after)
    if (!match) {
      located = false
      break
    }
    if (match.start > cursor) {
      pushSegment(segments, afterText.slice(cursor, match.start), false)
    }
    pushSegment(
      segments,
      match.text,
      row.change === 'modified' || row.change === 'added',
    )
    cursor = match.start + match.text.length
  }
  if (!located) return inlineDiff(beforeText, afterText).after
  if (cursor < afterText.length) {
    pushSegment(segments, afterText.slice(cursor), false)
  }
  return segments.length > 0 ? segments : [{ text: afterText, changed: false }]
}

/**
 * Explicit one-unit redline: the selected first-level unit is red as a whole
 * (including its child steps and 师：/幼： lines), while every other unit keeps
 * the normal color even when numbering advanced. Falls back to the general
 * row redline when the frozen target no longer maps to this text.
 */
export function processTargetRedline(
  beforeText: string,
  afterText: string,
  target: ProcessTarget | null | undefined,
): DiffSegment[] {
  if (!target) return processRedline(beforeText, afterText)
  const beforeUnits = splitProcessUnits(beforeText)
  const afterUnits = splitProcessUnits(afterText)
  if (
    target.mode === 'insert'
    && beforeUnits.length === 1
    && afterUnits.length === 1
    && beforeUnits[0].number === ''
  ) {
    // The backend's whole-process insert keeps both paragraphs in one
    // unnumbered stage; a character diff is the only honest single-unit view.
    return processDisplayRedline(beforeText, afterText)
  }
  const selected = target.mode === 'insert' ? target.index + 1 : target.index
  if (selected < 1 || selected > afterUnits.length) {
    return processRedline(beforeText, afterText)
  }
  if (target.mode === 'insert' && afterUnits.length <= beforeUnits.length) {
    return processRedline(beforeText, afterText)
  }
  const beforeUnit = beforeUnits[selected - 1]
  const afterUnit = afterUnits[selected - 1]
  if (
    target.mode === 'modify'
    && beforeUnit
    && normalize(beforeUnit.body) === normalize(afterUnit.body)
  ) {
    return normalize(beforeText) === normalize(afterText)
      ? [{ text: afterText, changed: false }]
      : processRedline(beforeText, afterText)
  }
  // Use the parser's own offsets, never indexOf: identical repeated stage or
  // child text must not redirect the red block to an earlier occurrence.
  const start = afterUnit.start
  const end = start + afterUnit.raw.length
  if (afterText.slice(start, end) !== afterUnit.raw) {
    return processRedline(beforeText, afterText)
  }
  const segments: DiffSegment[] = []
  if (start > 0) pushSegment(segments, afterText.slice(0, start), false)
  pushSegment(segments, afterUnit.raw, true)
  if (end < afterText.length) pushSegment(segments, afterText.slice(end), false)
  return segments
}

/**
 * Reopen/legacy insertion fallback: detect exactly one added first-level unit
 * without requiring the original instruction. Renumbered existing units stay
 * normal. Ambiguous duplicate-stage cases fall through to the character diff
 * instead of guessing an occurrence.
 */
export function processInsertAwareRedline(
  beforeText: string,
  afterText: string,
): DiffSegment[] | null {
  const before = splitProcessUnits(beforeText)
  const after = splitProcessUnits(afterText)
  if (before.length === 0 || after.length !== before.length + 1) return null
  const beforeKeys = before.map((unit) => normalize(unit.body))
  const afterKeys = after.map((unit) => normalize(unit.body))
  const candidates: number[] = []
  for (let inserted = 0; inserted < afterKeys.length; inserted += 1) {
    let matches = true
    let left = 0
    for (let right = 0; right < afterKeys.length; right += 1) {
      if (right === inserted) continue
      if (afterKeys[right] !== beforeKeys[left]) {
        matches = false
        break
      }
      left += 1
    }
    if (matches && left === beforeKeys.length) candidates.push(inserted)
  }
  if (candidates.length !== 1) return null
  const unit = after[candidates[0]]
  const start = unit.start
  const end = start + unit.raw.length
  if (afterText.slice(start, end) !== unit.raw) return null
  const segments: DiffSegment[] = []
  if (start > 0) pushSegment(segments, afterText.slice(0, start), false)
  pushSegment(segments, unit.raw, true)
  if (end < afterText.length) pushSegment(segments, afterText.slice(end), false)
  return segments
}

/**
 * The normal one-copy display entry. Explicit targets keep the whole first-level
 * unit red; an unambiguous saved insertion marks only the new unit so numbering
 * reflow never turns red; every ordinary edit keeps the original character-level
 * comparison semantics.
 */
export function processDisplayRedline(
  beforeText: string,
  afterText: string,
  target: ProcessTarget | null | undefined = null,
): DiffSegment[] {
  if (target) return processTargetRedline(beforeText, afterText, target)
  const inserted = processInsertAwareRedline(beforeText, afterText)
  if (inserted) return inserted
  return inlineDiff(beforeText, afterText).after
}

function pushSegment(target: DiffSegment[], text: string, changed: boolean): void {
  if (text === '') return
  const last = target[target.length - 1]
  if (last && last.changed === changed) last.text += text
  else target.push({ text, changed })
}

export function parseProcessChange(value: unknown): ProcessChangeMeta | null {
  if (!value || typeof value !== 'object' || Array.isArray(value)) return null
  const source = value as Record<string, unknown>
  const operation = source.operation
  if (operation === 'no_change') {
    return { operation, stepIndex: null, afterStepIndex: null }
  }
  if (operation === 'replace') {
    const index = source.step_index
    if (typeof index === 'number' && Number.isInteger(index) && index >= 1) {
      return { operation, stepIndex: index, afterStepIndex: null }
    }
    return null
  }
  if (operation === 'insert') {
    const index = source.after_step_index
    if (typeof index === 'number' && Number.isInteger(index) && index >= 0) {
      return { operation, stepIndex: null, afterStepIndex: index }
    }
    return null
  }
  return null
}

export function processTargetFromChange(
  change: ProcessChangeMeta | null | undefined,
): ProcessTarget | null {
  if (!change) return null
  if (change.operation === 'replace' && change.stepIndex !== null) {
    return { mode: 'modify', index: change.stepIndex }
  }
  if (change.operation === 'insert' && change.afterStepIndex !== null) {
    return { mode: 'insert', index: change.afterStepIndex }
  }
  return null
}

export function processChangeRedline(
  beforeText: string,
  afterText: string,
  change: ProcessChangeMeta | null | undefined,
): DiffSegment[] {
  if (afterText === '') return []
  if (!change) return processDisplayRedline(beforeText, afterText)
  if (change.operation === 'no_change') {
    return [{ text: afterText, changed: false }]
  }
  const target = processTargetFromChange(change)
  if (!target) return processDisplayRedline(beforeText, afterText)
  return processTargetRedline(beforeText, afterText, target)
}
