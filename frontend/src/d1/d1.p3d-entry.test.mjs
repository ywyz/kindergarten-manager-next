// Standalone P3d entry, reusing the signed desktop harness without its runner.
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
const { mount, site, auth, renderAppWithState, waitUntil, Harness, jsonResponse } = vm.compileFunction(
  source.slice(begin, end) + '\nreturn { mount, site, auth, renderAppWithState, waitUntil, Harness, jsonResponse }',
  Object.keys(args), { filename: file })(...Object.values(args))
const day = '2026-11-03'
const plan = 'b'.repeat(32)
await mount(site, 'ready', async ({ s, give, calls }) => {
  const now = Date.now()
  const session = { ...auth, personal_schema: 1, revision: 1, mode: 'manual', ready: true, baseline: 3,
    verified_at: now, expires_at: now+60000, verify_due_at: now+30000, verify_interval_ms: 30000 }
  give('entry', { page: 'once' })
  give('resume', structuredClone(session))
  s.copyTeacher.value = 'alice'
  s.copyPassword.value = 'fixture'
  await s.copyAction('resume')
  assert.match(await renderAppWithState(s), /data-d1="personal-date"/)
  assert.equal(calls.length, 2)
  s.personalDate.value = day
  const view = { ...session, date: day, baseline: 0, plan_id: null, body: '', status: 'empty', position: 3 }
  give('personal-pull', structuredClone(view))
  await s.personalAction('pull')
  s.personalText.value = '合成输入'
  give('personal-stage', {}, 507)
  s.stagePersonal()
  await waitUntil(() => s.personalNotice.value.includes('保护失败'), 'failed stage')
  assert.equal(s.currentBlockingDraft().kind, 'material')
  give('personal-stage', { ...view, body: '合成输入', draft: true, status: 'draft' })
  s.stagePersonal()
  await waitUntil(() => !s.personalDirty.value, 'protected input')
  const pending = { ...view, pending: true, body: '合成输入', op_no: 'p3d', status: 'pending' }
  give('personal-save', structuredClone(pending))
  await s.personalAction('save')
  assert.equal(calls.at(-1)[1].baseline, 0)
  assert.equal(calls.at(-1)[1].plan_id, null)
  assert.ok(!calls.some(([k]) => k.includes('upload')))
  give('personal-upload', { ...pending, status: 'unknown' })
  await s.personalAction('upload')
  assert.equal(calls.at(-1)[1].op_no, 'p3d')
  assert.match(await renderAppWithState(s), /结果未决/)
  give('personal-lookup', { ...pending, status: 'conflict', deleted: true })
  await s.personalAction('lookup')
  assert.match(await renderAppWithState(s), /删除标记/)
  assert.equal(s.personalText.value, '合成输入')
  assert.equal(s.copyBody.value, '')
  s.lockCopy('结束')
  assert.doesNotMatch(await renderAppWithState(s), /合成输入|personal-daily/)
})
console.log('PASS Windows date input, protected close, manual intent, unknown and deletion')

const session = { ...auth, authenticated: true, boundary: 'kindergarten', device_key_id: null,
  account: 'alice', guard: 'a'.repeat(64), slot: 'c'.repeat(32), plan_id: 'd'.repeat(32),
  personal_schema: 1, key_version: 1, head: 3, rotation_id: null, expires_at: Date.now()+120000 }
let current = session, version, receipt, sends = 0, lost = true, corrupt = false
const paths = []
const h = new Harness({ fetchImpl: (url, opts) => {
  assert.equal(opts.headers['X-KG-Page'], current.guard)
  assert.equal(opts.credentials, 'same-origin')
  assert.equal(opts.cache, 'no-store')
  const route = url.slice('/api/web/'.length)
  paths.push(route)
  const ok = body => jsonResponse({ status: 200, body: structuredClone(body) })
  if (route === 'session') return ok(current)
  if (route.startsWith('personal/changes?')) return ok({ schema: 1, epoch: 'one', next_cursor: 'next',
    items: version ? [version] : [], has_more: false })
  if (route === 'personal/daily/versions') {
    sends++
    const data = JSON.parse(opts.body)
    assert.equal(data.date, day)
    assert.equal(data.plan_id, null)
    assert.equal(data.baseline, 0)
    assert.equal(data.identity.date, session.identity.date)
    receipt = { schema: 1, status: 'matched', date: day, plan_id: plan, version: 1, result_version: 1,
      baseline: 0, op_no: data.op_no, content_fp: data.content_fp, position: 4, kind: 'upsert' }
    version = { ...receipt, body: data.body }
    if (lost) return jsonResponse('network-error')
    return ok(receipt)
  }
  if (route === 'personal/operations/'+receipt.op_no) return ok(receipt)
  if (route === `personal/daily/${plan}/versions/1`) return ok(corrupt ? { ...version, body: '异文' } : version)
  throw Error('unexpected route')
} })
const daily = h.requireFrom('./personalDaily').useWebDaily(() => current, () => daily.lock())
const ui = daily.ui.value
assert.equal(ui.enabled, false)
daily.enable(session)
ui.date = day
await daily.run('pull')
assert.equal(ui.loaded, day)
ui.body = '其他日期'
daily.edit()
assert.equal(daily.risk(), true)
await daily.run('save')
assert.equal(ui.status, 'unknown')
assert.equal(sends, 1)
const op = ui.op
daily.lock()
assert.equal(ui.body, '')
current = { ...session, account: 'bob' }
daily.enable(current)
assert.equal(ui.enabled, false)
current = session
daily.enable(current)
assert.equal(ui.op, op)
corrupt = true
await daily.run('lookup')
assert.equal(ui.status, 'unknown')
corrupt = lost = false
await daily.run('lookup')
assert.equal(ui.status, 'confirmed')
assert.equal(ui.baseline, 1)
assert.equal(ui.body, '其他日期')
assert.equal(daily.risk(), false)
assert.equal(sends, 1)
assert.equal(paths.filter(p => p === 'personal/operations/'+op).length, 2)
await daily.run('pull')
assert.equal(ui.remote.body, '其他日期')
console.log('PASS Web date create, lost reply, original operation, body verification and scope')

// A later save competes with an advanced remote head. Expire the first
// scan in mid-page, replay the prefix, then consume the trusted tombstone.
const hash = h.requireFrom('./runtime').sha256Hex
const removed = { ...receipt, op_no: 'remove1', kind: 'delete', baseline: 1, result_version: 2,
  version: 2, position: 8, content_fp: await hash('') }
let scans = 0, attempts = 0
h.fetchImpl = (url, options) => {
  const result = (body, status = 200) => jsonResponse({ status, body: structuredClone(body) })
  if (url === '/api/web/session') return result(current)
  if (url === '/api/web/personal/daily/versions') {
    attempts++
    const data = JSON.parse(options.body)
    assert.equal(data.baseline, 1)
    assert.equal(data.plan_id, plan)
    return result({ error: { code: 'VERSION_CONFLICT' } }, 409)
  }
  if (url === '/api/web/personal/changes?limit=20') {
    scans++
    return result({ schema: 1, epoch: 'e'+scans, items: [version], next_cursor: 'c'+scans, has_more: true })
  }
  if (url.endsWith('&cursor=c1')) return result({ error: { code: 'CURSOR_EXPIRED' } }, 410)
  assert.ok(url.endsWith('&cursor=c2'))
  return result({ schema: 1, epoch: 'e2', items: [removed], next_cursor: 'tail', has_more: false })
}
ui.body = '保留冲突输入'
daily.edit()
await daily.run('save')
assert.equal(ui.status, 'conflict')
const contested = ui.op
await daily.run('pull')
assert.equal(scans, 2)
assert.equal(ui.remote.kind, 'delete')
assert.equal(ui.op, contested)
assert.equal(ui.body, '保留冲突输入')
assert.equal(daily.risk(), true)
await daily.run('save')
assert.equal(attempts, 1)
console.log('PASS Web version conflict, expired cursor, tombstone and protected input')
