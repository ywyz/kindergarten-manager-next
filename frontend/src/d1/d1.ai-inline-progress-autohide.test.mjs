/**
 * 2026-12-12 inline progress lifetime (supersedes the 2026-11-29 rule).
 *
 * Incomplete work never auto-hides: queued, claimed, thinking, dispatching,
 * retry_wait, unknown, failed and paused cards stay until the teacher closes
 * them or a new attempt starts.  Only a real completed success starts the
 * 10-second countdown.  Repeated polling, summary updates and elapsed ticks do
 * not restart that timer for the same attempt.
 */
import assert from 'node:assert/strict'
import fs from 'node:fs'
import path from 'node:path'
import vm from 'node:vm'
import { fileURLToPath } from 'node:url'
import { compileScript, parse } from '@vue/compiler-sfc'
import ts from 'typescript'
import * as vue from 'vue'
import { mountSetup } from './test-support/vue-lifecycle.mjs'

const d1Dir = path.dirname(fileURLToPath(import.meta.url))
const file = path.join(d1Dir, 'ai-inline-progress.vue')
const source = fs.readFileSync(file, 'utf8')
const descriptor = parse(source, { filename: file }).descriptor
const compiled = compileScript(descriptor, {
  id: 'inline-autohide',
  inlineTemplate: false,
}).content
const js = ts.transpileModule(compiled, {
  compilerOptions: {
    module: ts.ModuleKind.CommonJS,
    target: ts.ScriptTarget.ES2022,
    esModuleInterop: true,
  },
  fileName: file,
}).outputText
const timers = new Map()
const cleared = []
let timerId = 0
const module = { exports: {} }
vm.runInNewContext(js, {
  module,
  exports: module.exports,
  require: (spec) => {
    if (spec === 'vue') return vue
    if (spec === './ai-progress') {
      return {
        progressToneFor: () => 'active',
        progressRetryMessage: (status) => status,
      }
    }
    throw new Error(`unexpected import ${spec}`)
  },
  setTimeout: (handler) => {
    timerId += 1
    timers.set(timerId, handler)
    return timerId
  },
  clearTimeout: (id) => {
    cleared.push(id)
    timers.delete(id)
  },
  console,
  Date,
  JSON,
  Math,
  Promise,
  Set,
  Map,
  Object,
  Array,
  String,
  Boolean,
}, { filename: file })

function fireTimers() {
  const pending = [...timers.values()]
  timers.clear()
  for (const handler of pending) handler()
}

const component = module.exports.default
function item(overrides = {}) {
  return {
    key: 'task-1',
    title: '生成',
    phase: 'thinking',
    status: 'dispatching',
    summary: '正在生成',
    detail: '',
    elapsedSeconds: 1,
    attemptNo: 1,
    actions: [],
    dismissible: false,
    ...overrides,
  }
}
const items = vue.reactive([item()])
const { state, unmount } = mountSetup(component, { items }, { expose() {}, emit() {} })

assert.equal(state.visibleItems.value.length, 1)
assert.equal(timers.size, 0, 'incomplete work has no auto-hide timer')
items[0].elapsedSeconds = 2
await vue.nextTick()
assert.equal(state.visibleItems.value.length, 1)
assert.equal(timers.size, 0, 'elapsed ticks do not create a timer while incomplete')

items[0].status = 'succeeded'
items[0].phase = 'completed'
items[0].summary = '候选已生成'
await vue.nextTick()
assert.equal(timers.size, 1, 'only completed success starts the 10-second countdown')
const firstTimer = [...timers.keys()][0]

items[0].elapsedSeconds = 3
items[0].summary = '候选已生成，正在核对采用'
await vue.nextTick()
assert.equal(timers.size, 1)
assert.deepEqual([...timers.keys()], [firstTimer], 'polling/summary updates do not restart the same completed timer')
assert.equal(state.visibleItems.value.length, 1)

// A new live state clears the pending completion timer instead of letting it
// hide a card that has gone back to work.
items[0].status = 'failed'
items[0].phase = 'failed'
items[0].summary = '生成失败，可手动重试'
await vue.nextTick()
assert.equal(state.visibleItems.value.length, 1)
assert.equal(timers.size, 0, 'failed work never auto-hides')
assert.ok(cleared.length >= 1, 'a stale success timer is cleared when work resumes')

items[0].status = 'succeeded'
items[0].phase = 'completed'
items[0].summary = '候选已生成'
await vue.nextTick()
assert.equal(timers.size, 1, 'success starts a new countdown after the failure state')
fireTimers()
assert.equal(state.visibleItems.value.length, 0, 'completed success hides after 10s')

items[0].elapsedSeconds = 4
await vue.nextTick()
assert.equal(state.visibleItems.value.length, 0, 'elapsed tick after completion does not reappear')

items[0].status = 'retry_wait'
items[0].phase = 'retry_wait'
items[0].attemptNo = 2
await vue.nextTick()
assert.equal(state.visibleItems.value.length, 1, 'a new attempt restores the card')
assert.equal(timers.size, 0, 'retry/waiting stays visible with no auto-hide timer')

items[0].status = 'succeeded'
items[0].phase = 'completed'
items[0].attemptNo = 2
items[0].completionPending = true
items[0].summary = '候选已生成，等待采用'
await vue.nextTick()
assert.equal(state.visibleItems.value.length, 1)
assert.equal(timers.size, 0, 'a success still waiting for review/adoption does not auto-hide')

items[0].completionPending = false
await vue.nextTick()
assert.equal(timers.size, 1, 'the countdown starts only when the completed work is truly finished')
fireTimers()
assert.equal(state.visibleItems.value.length, 0)

items[0].status = 'outcome_unknown'
items[0].phase = 'unknown'
items[0].summary = '结果不明，请先核对'
await vue.nextTick()
assert.equal(state.visibleItems.value.length, 1)
assert.equal(timers.size, 0, 'unknown receipts stay visible for explicit review')

items[0].status = 'paused'
items[0].phase = 'paused'
items[0].summary = '已暂停'
await vue.nextTick()
assert.equal(state.visibleItems.value.length, 1)
assert.equal(timers.size, 0, 'paused work stays visible for explicit action')

// A later operation that reuses the visible key must reappear even though the
// previous successful card was already auto-hidden.
items[0].status = 'succeeded'
items[0].phase = 'completed'
items[0].completionPending = false
items[0].runKey = 'next-operation'
items[0].attemptNo = 3
await vue.nextTick()
assert.equal(state.visibleItems.value.length, 1, 'a new same-key operation restores the card')
assert.equal(timers.size, 1, 'the new operation gets its own completion countdown')
const pendingTimer = [...timers.keys()][0]
unmount()
assert.equal(timers.size, 0, 'unmount clears the pending auto-hide timer')
assert.ok(cleared.includes(pendingTimer), 'the cleared completion timer is released on unmount')

console.log('inline-progress-autohide: 1 check passed')
