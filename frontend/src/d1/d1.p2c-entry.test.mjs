// Independent entry: use the same real App setup and template as P2b.
import assert from 'node:assert/strict'
import fs from 'node:fs'
import path from 'node:path'
import vm from 'node:vm'
import { fileURLToPath } from 'node:url'
import { compileScript, compileTemplate, parse } from '@vue/compiler-sfc'
import ts from 'typescript'
import * as vue from 'vue'
import { renderToString } from 'vue/server-renderer'

const d1Dir = path.dirname(fileURLToPath(import.meta.url))
const file = path.join(d1Dir, 'd1.p2b-entry.test.mjs')
const source = fs.readFileSync(file, 'utf8')
const begin = source.indexOf('const file = path.join(')
const end = source.indexOf("await mount('', 'uninitialized'")
assert.ok(begin >= 0 && end > begin)
const args = { assert, fs, path, vm, vue, ts, compileScript, compileTemplate, parse, d1Dir, renderToString }
const { mount: mountDesktop, site, auth, renderAppWithState, waitUntil, DesktopHarness, deferred } = vm.compileFunction(
  source.slice(begin, end) + '\nreturn { mount, site, auth, renderAppWithState, waitUntil, DesktopHarness, deferred }',
  Object.keys(args), { filename: file })(...Object.values(args))

// Control only this entry's renderer clock. Fire the actual scheduled callback.
let now = Date.now()
const timers = new Map()
async function mount(copySite, status, test) {
  // Each renderer owns its timers, even when both grants have the same deadline.
  timers.clear()
  await mountDesktop(copySite, status, ctx => test({
    ...ctx,
    // The shared harness returns the supplied body by reference. Give Vue a
    // fresh response tree, as with a separate JSON parse for each request.
    give: (key, body, code) => ctx.give(key, structuredClone(body), code),
  }))
}
const sandbox = DesktopHarness.prototype._sandbox
DesktopHarness.prototype._sandbox = function (module) {
  const env = sandbox.call(this, module)
  if (this._currentFile?.endsWith('App.vue')) {
    env.Date = class extends Date { static now() { return now } }
    env.setTimeout = (fn, delay) => { const id = {}; timers.set(id, { fn, at: now+delay }); return id }
    env.clearTimeout = id => timers.delete(id)
    env.setInterval = () => ({})
    env.clearInterval = () => {}
  }
  return env
}
const view = {
  current_term_id: 'fall', term_id: 'fall', manifest_id: 'm1',
  terms: [{ term_id: 'fall', name: '秋季' }, { term_id: 'spring', name: '春季' }],
  config: { class_id: '101', term_name: '秋季', calendar: '教学日' }, done: 1, complete: false,
  items: [{ key: 'r:p:1', record_id: 'p', version: 1, status: 'ready', size: 6 },
    { key: 'a:f', record_id: 'p', version: 1, attachment_id: 'f', status: 'pending', size: 80 }],
}
async function start(s, give) {
  const state = { ...auth, mode: 'manual', revision: 1, baseline: 3, ready: true, body: '基准',
    materials_enabled: true, material_error: '', materials: structuredClone(view), verified_at: now, verify_due_at: now+8000,
    verify_interval_ms: 8000, expires_at: now+60000 }
  give('entry', { page: 'start' })
  give('resume', state)
  s.copyTeacher.value = 'alice'
  s.copyPassword.value = 'fixture'
  await s.copyAction('resume')
  assert.equal(s.copySession.value.mode, 'manual')
  return state
}
await mount(site, 'ready', async ({ s, give, calls }) => {
  const state = await start(s, give)
  const html = await renderAppWithState(s)
  assert.match(html, /下次核验/)
  assert.match(html, /整学期未就绪/)
  assert.match(html, /尚未下载，按需获取/)
  assert.match(html, /教学日/)
  give('open-item', { ...state, materials: { ...view, opened: { key: 'r:p:1', body: '原文' } } })
  await s.materialAction('open-item', 'fall', 'r:p:1')
  assert.match(await renderAppWithState(s), /原文/)
  s.copyBody.value = '保留输入'
  give('stage', { ...state, draft: '保留输入' })
  s.stageCopy()
  give('prepare', { ...state, material_error: 'disk' })
  await s.materialAction('prepare', 'fall')
  assert.match(await renderAppWithState(s), /检查磁盘空间/)
  assert.match(await renderAppWithState(s), /整学期未就绪/)
  assert.equal(s.copySession.value.material_error, 'disk')
  assert.equal(state.material_error, '')
  assert.equal(s.copyBody.value, '保留输入')
  assert.equal(calls.at(-1)[1].confirm, true)
  const done = { ...view, items: view.items.map(i => ({ ...i, status: 'ready' })), done: 2, complete: true }
  give('prepare', { ...state, materials: done })
  await s.materialAction('prepare', 'fall')
  assert.match(await renderAppWithState(s), /整学期已就绪/)
  assert.doesNotMatch(await renderAppWithState(s), /检查磁盘空间/)
  assert.equal(s.copySession.value.material_error, '')
  give('open-item', { ...state, materials: { ...done, opened: { key: 'a:f', mime: 'image/png', data_b64: 'YQ==' } } })
  await s.materialAction('open-item', 'fall', 'a:f')
  assert.match(await renderAppWithState(s), /data-d1="offline-image"/)
  assert.equal(s.copyBody.value, '保留输入')
  give('save', { ...state, materials: done, body: '保留输入', pending: 1 })
  await s.copyAction('save')
  assert.equal(s.copyDirty.value, false)
  assert.ok(!calls.some(([name]) => name === 'upload'))
})
console.log('PASS term status, local reads, disk failure and manual input isolation')

await mount(site, 'ready', async ({ s, give, calls, queue }) => {
  const state = await start(s, give)
  const late = deferred()
  queue.push({ key: 'verify', result: late.promise })
  s.copyBody.value = '到期输入'
  s.pollCopy()
  await waitUntil(() => calls.at(-1)[0] === 'verify', 'verify in flight')
  now = state.verify_due_at-1
  assert.equal(s.checkCopyTime(), true)
  const expiry = [...timers.values()].find(t => t.at === state.verify_due_at)
  assert.ok(expiry)
  give('rescue', {}, 507)
  now++
  expiry.fn()
  await waitUntil(() => s.copyNotice.value.includes('重试保护'), 'failed rescue')
  assert.equal(s.copySession.value, null)
  assert.equal(s.copyRescue.value, true)
  assert.equal(s.currentBlockingDraft().kind, 'material')
  assert.doesNotMatch(await renderAppWithState(s), /offline-materials|到期输入/)
  await s.copyAction('login')
  assert.equal(calls.at(-1)[0], 'rescue')
  late.resolve({ status: 200, body: structuredClone({ ...state, verified_at: now-1, verify_due_at: now-1+8000 }) })
  give('rescue', { protected: true })
  await s.retryRescue()
  assert.equal(calls.at(-1)[1].body, '到期输入')
  assert.equal(s.copyRescue.value, false)
  assert.equal(s.copySession.value, null)
  assert.equal(s.context.value.profile.id, 'old')
})
console.log('PASS exact deadline, failed protection, retry and late verification')
