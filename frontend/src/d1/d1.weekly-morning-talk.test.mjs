/**
 * 2026-12-13 teacher feedback: weekly morning talks must be submitted one at a
 * time because the local task service keeps a same-week same-kind mutex.  This
 * test exercises the queue directly, including partial failure, unknown
 * receipts and a changed saved draft.
 */
import assert from 'node:assert/strict'
import fs from 'node:fs'
import path from 'node:path'
import vm from 'node:vm'
import ts from 'typescript'
import { fileURLToPath } from 'node:url'

const d1Dir = path.dirname(fileURLToPath(import.meta.url))
let passed = 0
function ok(name) {
  passed += 1
  console.log(`  ok - ${name}`)
}
function loadTsModule(file, requireMap) {
  const source = fs.readFileSync(file, 'utf8')
  const js = ts.transpileModule(source, {
    compilerOptions: {
      module: ts.ModuleKind.CommonJS,
      target: ts.ScriptTarget.ES2022,
    },
    fileName: file,
  }).outputText
  const mod = { exports: {} }
  vm.runInNewContext(js, {
    module: mod,
    exports: mod.exports,
    require: (spec) => {
      if (requireMap[spec]) return requireMap[spec]
      throw new Error(`unexpected ${spec}`)
    },
    console,
    Date,
    JSON,
    Math,
    Promise,
    setTimeout,
    clearTimeout,
    URLSearchParams,
    structuredClone,
    crypto: { randomUUID: () => `uuid-${Math.random()}` },
  }, { filename: file })
  return mod.exports
}

const clientStub = {
  ApiError: class ApiError extends Error {},
  apiGet: async () => ({}),
  apiPost: async () => ({}),
  apiPatch: async () => ({}),
  getSessionEpoch: () => 1,
  pathSegment: (value) => encodeURIComponent(String(value)),
}
const weekly = loadTsModule(path.join(d1Dir, 'weekly.ts'), { './client': clientStub })
const directional = loadTsModule(path.join(d1Dir, 'directional-revision.ts'), {
  './client': clientStub,
})
const queue = loadTsModule(path.join(d1Dir, 'weekly-morning-talk.ts'), {
  './directional-revision': directional,
  './weekly': weekly,
})

function makeTask(id) {
  return { id, status: 'pending', reason: null, candidate: null }
}

function harness({
  failDay = '',
  unknownDay = '',
  changeVersionAfterFirstTask = false,
  changeBasisAfterFirstTask = false,
  saveOutcome = 'saved',
  existingTalkDay = '',
} = {}) {
  let version = 3
  let activeTask = null
  let created = 0
  let contextCalls = 0
  const log = []
  const written = []
  const tasks = new Map()
  const days = [{ date: '2026-11-02' }, { date: '2026-11-03' }]
  const live = Object.fromEntries(days.map((day) => [day.date, {
    day_state: 'teaching',
    effective: {
      morning_talk_topic: day.date === existingTalkDay ? '已有晨谈' : '',
      group_activity_theme: '主题活动',
    },
    override: { morning_talk_topic: null },
  }]))
  const hooks = {
    planId: 'plan-1',
    isAlive: () => true,
    savedVersion: () => version,
    liveDay: (date) => live[date],
    readContext: async (date) => {
      contextCalls += 1
      const changed = changeBasisAfterFirstTask && contextCalls > 1
      return {
        can_generate: true,
        reason: null,
        group_activity_theme: changed ? '另一个主题' : '主题活动',
        group_activity_objectives: '活动目标',
        group_activity_process: '活动过程',
        date,
      }
    },
    createTask: async (body) => {
      if (activeTask !== null) {
        throw new Error('LocalAiTaskActive: same week task already live')
      }
      created += 1
      const id = `task-${created}`
      activeTask = id
      tasks.set(id, makeTask(id))
      log.push(`create:${body.scope.field}`)
      return tasks.get(id)
    },
    readTask: async (id) => {
      log.push(`read:${id}`)
      const task = tasks.get(id)
      const date = id === 'task-1' ? '2026-11-02' : '2026-11-03'
      activeTask = null
      if (id === 'task-1' && changeVersionAfterFirstTask) version += 1
      if (date === unknownDay) {
        task.status = 'outcome_unknown'
        return { ...task }
      }
      if (date === failDay) {
        task.status = 'failed'
        task.reason = 'provider_error'
        return { ...task }
      }
      task.status = 'succeeded'
      task.candidate = {
        status: 'proposed',
        replacement: `晨谈正文 ${date}`,
        question: '',
        notice: '',
      }
      return { ...task }
    },
    writeReplacement: (date, replacement) => {
      live[date].override.morning_talk_topic = replacement
      written.push(`${date}:${replacement}`)
      log.push(`write:${date}`)
    },
    save: async () => {
      log.push('save')
      if (saveOutcome !== 'saved' && saveOutcome !== 'unchanged') return saveOutcome
      version += 1
      return saveOutcome
    },
    saveFailureMessage: () => '保存结果未确认',
  }
  return { hooks, days, log, written, tasks, getVersion: () => version, getCreated: () => created }
}

{
  const h = harness()
  const result = await queue.runMorningTalkQueue(h.days, { ...h.hooks, delay: async () => {} })
  assert.equal(result.ok, true, result.message)
  assert.equal(result.written, 2)
  assert.deepEqual(h.written.map((item) => item.split(':')[0]), ['2026-11-02', '2026-11-03'])
  assert.deepEqual(h.log, [
    'create:morning_talk.2026-11-02',
    'read:task-1',
    'write:2026-11-02',
    'save',
    'create:morning_talk.2026-11-03',
    'read:task-2',
    'write:2026-11-03',
    'save',
  ])
  assert.equal(h.getVersion(), 5, 'each written day advances the saved version')
  assert.equal(h.getCreated(), 2)
  ok('two morning talks are submitted serially, each after the prior task is terminal')
}

{
  const h = harness({ failDay: '2026-11-03' })
  const result = await queue.runMorningTalkQueue(h.days, { ...h.hooks, delay: async () => {} })
  assert.equal(result.ok, false)
  assert.equal(result.written, 1)
  assert.match(result.message, /已写入 1 条晨谈/)
  assert.match(result.message, /2026-11-03/)
  assert.match(result.message, /供应商返回错误|provider_error/)
  assert.equal(h.getCreated(), 2, 'a failed day is reported and is never automatically resent')
  ok('a partial failure keeps the successful day and reports the exact failed day')
}

{
  const h = harness({ unknownDay: '2026-11-02' })
  const result = await queue.runMorningTalkQueue(h.days, { ...h.hooks, delay: async () => {} })
  assert.equal(result.ok, false)
  assert.equal(result.written, 1)
  assert.match(result.message, /结果不明/)
  assert.match(result.message, /不会自动重发/)
  assert.equal(h.getCreated(), 2, 'only the next day is submitted; the unknown day is not resent')
  assert.deepEqual(h.written.map((item) => item.split(':')[0]), ['2026-11-03'])
  ok('an unknown morning-talk task is never resent while later days still run')
}

{
  const h = harness({ changeVersionAfterFirstTask: true })
  const result = await queue.runMorningTalkQueue(h.days, { ...h.hooks, delay: async () => {} })
  assert.equal(result.ok, false)
  assert.match(result.message, /草稿已保存或变化/)
  assert.equal(h.written.length, 0, 'a result from a stale saved version is never written')
  assert.equal(h.getCreated(), 1, 'the queue stops instead of submitting against a newer draft')
  ok('a saved-draft change during the task blocks the write and the remaining queue')
}

{
  const h = harness({ changeBasisAfterFirstTask: true })
  const result = await queue.runMorningTalkQueue(h.days, { ...h.hooks, delay: async () => {} })
  assert.equal(result.ok, false)
  assert.match(result.message, /依据已变化/)
  assert.equal(h.written.length, 0)
  ok('a changed daily activity basis is re-read and rejected before writing')
}

{
  const h = harness({ saveOutcome: 'indeterminate' })
  const result = await queue.runMorningTalkQueue(h.days, { ...h.hooks, delay: async () => {} })
  assert.equal(result.ok, false)
  assert.match(result.message, /保存未完成/)
  assert.equal(h.getCreated(), 1, 'a save lock/failure stops the chain before the next task')
  ok('a save that is not confirmed keeps the first result and never starts the next task')
}

{
  const h = harness({ existingTalkDay: '2026-11-02' })
  const result = await queue.runMorningTalkQueue(h.days, { ...h.hooks, delay: async () => {} })
  assert.equal(result.ok, true, result.message)
  assert.equal(result.written, 1)
  assert.equal(h.getCreated(), 1)
  ok('an existing morning talk is preserved and only the blank day is generated')
}

{
  const h = harness()
  let alive = true
  const readContext = h.hooks.readContext
  const result = await queue.runMorningTalkQueue(h.days, {
    ...h.hooks,
    isAlive: () => alive,
    readContext: async (date) => {
      const context = await readContext(date)
      alive = false
      return context
    },
    delay: async () => {},
  })
  assert.equal(result.ok, false)
  assert.equal(h.getCreated(), 0, 'leaving after reading the basis starts no paid morning-talk task')
  assert.equal(h.written.length, 0)
  assert.equal(h.log.includes('save'), false)
  ok('leaving before task submission stops the morning-talk queue without starting a new task or saving')
}

{
  const h = harness()
  let alive = true
  const readTask = h.hooks.readTask
  const result = await queue.runMorningTalkQueue(h.days, {
    ...h.hooks,
    isAlive: () => alive,
    readTask: async (id) => {
      const task = await readTask(id)
      alive = false
      return task
    },
    delay: async () => {},
  })
  assert.equal(result.ok, false)
  assert.equal(h.getCreated(), 1, 'the already submitted task is not duplicated after leaving')
  assert.equal(h.written.length, 0, 'a late result is discarded instead of written after leaving')
  assert.equal(h.log.includes('save'), false)
  ok('leaving while waiting discards a late morning-talk result without writing or starting the next day')
}

console.log(`weekly-morning-talk: ${passed} checks passed`)
