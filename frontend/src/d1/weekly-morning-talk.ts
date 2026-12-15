/**
 * Serial weekly morning-talk generation.
 *
 * The local AI task service allows only one live directional-revision task per
 * weekly plan, so each day must be submitted only after the previous day's
 * task is terminal.  This module keeps that ordering testable without Vue and
 * never resends an unknown/failed request.
 */
import {
  buildDirectionalRevisionBody,
  createDirectionalRevision,
  directionalReasonLabel,
  directionalTaskIsLive,
  getDirectionalRevision,
  newDirectionalRequestId,
  wholeDirectionalSelection,
  type DirectionalTask,
} from './directional-revision'
import { projectWeeklyError } from './weekly'

export const MORNING_TALK_INSTRUCTION =
  '只根据上面的集体活动，写一条简短的晨间谈话主题，一句话，不超过40字；不要输出编号、问答、“师：/幼：”、教师引导过程、标题前缀、换行或解释。'

export interface MorningTalkContext {
  can_generate: boolean
  reason: string | null
  group_activity_theme: string | null
  group_activity_objectives: string | null
  group_activity_process: string | null
}

export interface MorningTalkLiveDay {
  day_state: string
  effective: {
    morning_talk_topic: string
    group_activity_theme: string
  }
  override: { morning_talk_topic: string | null }
}

export interface MorningTalkQueueDay {
  date: string
}

export interface MorningTalkQueueHooks {
  planId: string
  isAlive: () => boolean
  savedVersion: () => number
  liveDay: (date: string) => MorningTalkLiveDay | undefined
  readContext: (date: string) => Promise<MorningTalkContext>
  createTask: typeof createDirectionalRevision
  readTask: typeof getDirectionalRevision
  writeReplacement: (date: string, replacement: string) => void
  save: () => Promise<string>
  saveFailureMessage: () => string
  report?: (text: string) => void
  delay?: (ms: number) => Promise<void>
  now?: () => number
  pollMs?: number
  deadlineMs?: number
}

export interface MorningTalkQueueResult {
  ok: boolean
  message: string
  written: number
  failures: string[]
}

export function morningTalkBasisLines(context: MorningTalkContext): string[] {
  const lines = [`活动主题：${context.group_activity_theme?.trim() || '（空）'}`]
  if (context.group_activity_objectives?.trim()) {
    lines.push(`活动目标：${context.group_activity_objectives.trim()}`)
  }
  if (context.group_activity_process?.trim()) {
    lines.push(`活动过程：${context.group_activity_process.trim()}`)
  }
  return lines
}

function defaultDelay(ms: number): Promise<void> {
  return new Promise((resolve) => setTimeout(resolve, ms))
}

function dayIsBlank(day: MorningTalkLiveDay | undefined): boolean {
  return Boolean(
    day
      && day.day_state === 'teaching'
      && !day.effective.morning_talk_topic.trim()
      && day.override.morning_talk_topic === null,
  )
}

export async function runMorningTalkQueue(
  days: readonly MorningTalkQueueDay[],
  hooks: MorningTalkQueueHooks,
): Promise<MorningTalkQueueResult> {
  if (!days.length) return { ok: true, message: '', written: 0, failures: [] }
  const delay = hooks.delay ?? defaultDelay
  const now = hooks.now ?? Date.now
  const pollMs = hooks.pollMs ?? 1500
  const deadline = now() + (hooks.deadlineMs ?? 8 * 60 * 1000)
  const failures: string[] = []
  let written = 0

  const result = (ok: boolean, message: string): MorningTalkQueueResult => ({
    ok,
    message,
    written,
    failures,
  })

  for (const [index, day] of days.entries()) {
    if (!hooks.isAlive()) {
      return result(false, '页面已关闭，未继续生成晨谈；已写入的内容与后续原任务保留')
    }
    const liveBefore = hooks.liveDay(day.date)
    if (!dayIsBlank(liveBefore)) {
      hooks.report?.(`晨谈 ${day.date} 已有内容或已明确清空，保留不覆盖`)
      continue
    }
    hooks.report?.(`正在生成晨谈（${index + 1}/${days.length}）：${day.date}…`)

    let context: MorningTalkContext
    try {
      context = await hooks.readContext(day.date)
    } catch (error) {
      failures.push(
        `${day.date} 晨谈依据读取失败：${projectWeeklyError(error).message}`,
      )
      continue
    }
    if (!hooks.isAlive()) {
      return result(false, '页面已关闭，未继续生成晨谈；已写入的内容与后续原任务保留')
    }
    if (!context.can_generate) {
      failures.push(
        `${day.date} 晨谈未生成：${context.reason || '当日活动依据不完整'}`,
      )
      continue
    }
    const fieldText = morningTalkBasisLines(context).join('\n')
    const theme = context.group_activity_theme?.trim() || ''
    const version = hooks.savedVersion()

    let task: DirectionalTask
    try {
      if (!hooks.isAlive()) {
        return result(false, '页面已关闭，未继续生成晨谈；已写入的内容与后续原任务保留')
      }
      task = await hooks.createTask(buildDirectionalRevisionBody({
        requestId: newDirectionalRequestId(),
        scope: {
          kind: 'weekly_record',
          record_id: hooks.planId,
          version,
          field: `morning_talk.${day.date}`,
        },
        fieldText,
        selection: wholeDirectionalSelection(fieldText),
        instruction: MORNING_TALK_INSTRUCTION,
      }))
    } catch (error) {
      failures.push(
        `${day.date} 晨谈提交结果未确认：${projectWeeklyError(error).message}`,
      )
      return result(
        false,
        `晨谈提交结果未确认：${failures.join('；')}；不会自动重发，请先核对原请求`,
      )
    }
    if (!hooks.isAlive()) {
      return result(false, '页面已关闭，晨谈原任务保留，未继续生成')
    }

    // Wait for this one task to become terminal before the next day is even
    // submitted; the server keeps a same-week same-kind mutex.
    let currentTask = task
    while (directionalTaskIsLive(currentTask.status)) {
      if (!hooks.isAlive()) {
        return result(false, '页面已关闭；晨谈原任务保留，未继续生成')
      }
      if (now() >= deadline) {
        failures.push(`${day.date} 晨谈等待超时，原任务保留`)
        return result(
          false,
          `晨谈生成等待超时：${failures.join('；')}；原任务保留，不会自动重发`,
        )
      }
      await delay(pollMs)
      try {
        currentTask = await hooks.readTask(task.id)
      } catch {
        // Keep the last known live state and retry only this read next tick.
      }
    }

    if (!hooks.isAlive()) {
      return result(false, '页面已关闭；晨谈原任务保留，未继续采用结果')
    }
    if (currentTask.status !== 'succeeded') {
      const why = currentTask.status === 'outcome_unknown'
        ? '结果不明（可能已发送，不会自动重发）'
        : directionalReasonLabel(currentTask.reason) || currentTask.status
      failures.push(`${day.date}：${why}`)
      continue
    }
    const replacement = currentTask.candidate?.replacement?.trim() ?? ''
    if (
      currentTask.candidate?.status !== 'proposed'
      || !replacement
      || replacement.length > 40
      || /[\r\n]/.test(replacement)
    ) {
      const why = currentTask.candidate?.question?.trim()
        || currentTask.candidate?.notice?.trim()
        || (currentTask.candidate?.status === 'no_change'
          ? 'AI 判断无需修改'
          : 'AI 未返回可用的单行简短晨谈主题')
      failures.push(`${day.date}：${why}`)
      continue
    }

    if (hooks.savedVersion() !== version) {
      failures.push(`${day.date}：草稿已保存或变化，结果未写入`)
      return result(
        false,
        `晨谈生成期间草稿已保存或变化：${failures.join('；')}；剩余晨谈未生成`,
      )
    }

    let currentContext: MorningTalkContext
    try {
      currentContext = await hooks.readContext(day.date)
    } catch (error) {
      failures.push(
        `${day.date}：晨谈依据读取失败（${projectWeeklyError(error).message}）`,
      )
      continue
    }
    if (!hooks.isAlive()) {
      return result(false, '页面已关闭；晨谈原任务保留，未继续采用结果')
    }
    const currentBasis = currentContext.can_generate
      ? morningTalkBasisLines(currentContext).join('\n')
      : ''
    if (
      !currentContext.can_generate
      || currentBasis !== fieldText
      || (currentContext.group_activity_theme?.trim() || '') !== theme
    ) {
      failures.push(`${day.date}：当日晨谈依据已变化，未写入`)
      continue
    }
    const liveAfter = hooks.liveDay(day.date)
    if (
      !dayIsBlank(liveAfter)
      || liveAfter?.effective.group_activity_theme.trim() !== theme
    ) {
      failures.push(`${day.date}：当日晨谈或集体活动依据已变化，未覆盖`)
      continue
    }
    if (!hooks.isAlive()) {
      return result(false, '页面已关闭；晨谈原任务保留，未继续采用结果')
    }

    hooks.writeReplacement(day.date, replacement)
    if (!hooks.isAlive()) {
      return result(false, '页面已关闭；晨谈已写入内容未保存，原任务保留')
    }
    let outcome: string
    try {
      outcome = await hooks.save()
    } catch (error) {
      failures.push(`${day.date} 已写入但保存未完成`)
      return result(
        false,
        `晨谈已生成但保存未完成：${projectWeeklyError(error).message}`,
      )
    }
    if (outcome !== 'saved' && outcome !== 'unchanged') {
      failures.push(`${day.date} 已写入但保存未完成`)
      return result(
        false,
        `晨谈已生成但保存未完成：${hooks.saveFailureMessage() || outcome}`,
      )
    }
    written += 1
    hooks.report?.(`已写入晨谈：${day.date}`)
  }

  if (!written && failures.length) {
    return result(
      false,
      `晨谈未生成：${failures.join('；')}。不会自动重发`,
    )
  }
  if (!written) return result(true, '')
  if (failures.length) {
    return result(
      false,
      `已写入 ${written} 条晨谈；未生成：${failures.join('；')}。不会自动重发`,
    )
  }
  return result(true, `已写入 ${written} 条晨谈。`)
}
