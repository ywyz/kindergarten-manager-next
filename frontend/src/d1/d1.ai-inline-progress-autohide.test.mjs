/**
 * 2026-11-29 inline progress auto-hide behavior.
 *
 * The real SFC setup runs with fake timers.  After 10 seconds without a
 * change the card is hidden; a real phase/status/attempt change shows it
 * again.  Elapsed-second ticks alone never count as progress.
 */
import assert from 'node:assert/strict'
import fs from 'node:fs'
import path from 'node:path'
import vm from 'node:vm'
import { fileURLToPath } from 'node:url'
import { compileScript, parse } from '@vue/compiler-sfc'
import ts from 'typescript'
import * as vue from 'vue'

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
}, { filename: file })

const component = module.exports.default
const items = vue.reactive([
  {
    key: 'task-1',
    title: '生成',
    phase: 'thinking',
    status: 'running',
    summary: '',
    detail: '',
    elapsedSeconds: 1,
    attemptNo: 1,
    actions: [],
    dismissible: false,
  },
])
const state = component.setup({ items }, { expose() {}, emit() {} })
assert.equal(state.visibleItems.value.length, 1)
assert.ok(timers.size >= 1, 'a quiet card has a hide timer')
for (const handler of [...timers.values()]) handler()
assert.equal(state.visibleItems.value.length, 0, 'hidden after 10s with no change')

// An elapsed-second tick alone must not reappear or reset the timer.
items[0].elapsedSeconds = 2
await vue.nextTick()
assert.equal(state.visibleItems.value.length, 0)

// A real phase/status change reappears and starts a fresh timer.
items[0].phase = 'dispatching'
items[0].status = 'claimed'
await vue.nextTick()
assert.equal(state.visibleItems.value.length, 1, 'genuine progress reappears')
assert.ok(timers.size >= 1, 'fresh hide timer after real progress')

console.log('inline-progress-autohide: 1 check passed')
