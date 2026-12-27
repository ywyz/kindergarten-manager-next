// Standalone Vue mount tests. Reuse the P2a harness without invoking its runner.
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
const file = path.join(d1Dir, 'd1.p2a-entry.test.mjs')
const source = fs.readFileSync(file, 'utf8')
function slice(start, end) {
  const a = source.indexOf(start)
  const b = source.indexOf(end, a + start.length)
  assert.ok(a >= 0 && b > a)
  return source.slice(a, b)
}
const bindings = { assert, fs, path, vm, vue, ts, compileScript, compileTemplate, parse,
  d1Dir, appFile: path.join(d1Dir, 'App.vue'), renderToString }
const { Harness, jsonResponse, desktopHost, waitUntil, renderAppWithState, deferred, IDENTITY_A } =
  vm.compileFunction([
    slice('function deferred()', 'function installWeb('),
    slice('function compileAppTemplate()', 'async function testWebNoBridgeRealMount('),
    slice('function desktopHost(', 'async function testDesktopLoopbackAndMissingToken('),
    'return { Harness, jsonResponse, desktopHost, waitUntil, renderAppWithState, deferred, IDENTITY_A }',
  ].join('\n'), Object.keys(bindings), { filename: file })(...Object.values(bindings))

// setup() loads the real App.vue directly. Its imported child SFCs need
// renderable doubles when the desktop shell is rendered on the server.
class DesktopHarness extends Harness {
  _require(spec, fromFile) {
    if (!spec.endsWith('.vue')) return super._require(spec, fromFile)
    const name = path.basename(spec, '.vue')
    return {
      name: `${name}Stub`,
      inheritAttrs: false,
      render() {
        return vue.h('span', { 'data-stub': name }, this.$slots.default?.())
      },
    }
  }
}

const site = 'http://127.0.0.1:39126'
const root = '/api/protected-copy/'
const auth = { ticket: 'a1', identity: { ...IDENTITY_A, teacher: '教师A' }, mode: 'unset',
  ready: false, offline: false, revision: 0, next_status: null, pending: 0, versions: [],
  verified_at: Date.now(), expires_at: Date.now()+120000, baseline: 0, body: '', draft: null }
async function mount(copySite, status, test) {
  const calls = [], queue = [], unexpected = []
  const h = new DesktopHarness({ fetchImpl: async (url, options) => {
    if (url.startsWith(root)) {
      const key = url.slice(root.length)
      calls.push([key, options.body ? JSON.parse(options.body) : null])
      const next = queue.shift()
      if (next?.key !== key || options.headers['X-App-Session'] !== 'launch-token-1') {
        unexpected.push(key)
        throw new Error('unexpected personal request')
      }
      return jsonResponse(await next.result)
    }
    const data = {
      '/api/local/context': { status, terms: [], profile: status === 'ready' ? { id: 'old' } : null },
      '/api/local/components': { components: [] },
      '/api/local/appearance': { mode: 'light', version: 1 },
      '/api/local/todos/desktop-preferences': { firstRunGuideSeen: true },
    }
    if (!Object.hasOwn(data, url) || options.method !== 'GET') unexpected.push(url)
    return jsonResponse({ status: 200, body: data[url] })
  } })
  const host = desktopHost()
  const bootstrap = host.api.get_bootstrap
  host.api.get_bootstrap = async () => ({ ...await bootstrap(), copy_site: copySite })
  h.window.location = { hostname: '127.0.0.1', protocol: 'http:', search: '' }
  h.window.pywebview = { api: host.api }
  h.document = { documentElement: { style: {}, classList: { toggle() {} } } }
  const { state: s } = h.setup('App.vue')
  const give = (key, body, code = 200) => queue.push({ key, result: { status: code, body } })
  try {
    h.runMounted()
    await waitUntil(() => s.bootState.value === status, 'local boot')
    assert.equal(s.copyEnabled.value, true)
    assert.equal(s.copyOnline.value, true)
    assert.equal(s.storeServer.value, true)
    assert.equal(s.uploadChoice.value, '')
    const html = await renderAppWithState(s)
    assert.match(html, /data-d1="copy-server"/)
    assert.match(html, /data-d1="copy-manual"/)
    assert.deepEqual(calls, [])
    await test({ s, calls, give, queue })
    assert.deepEqual(unexpected, [])
    assert.deepEqual(queue, [])
  } finally { h.unmount() }
}

await mount('', 'uninitialized', async ({ s, calls }) => {
  assert.match(await renderAppWithState(s), /尚未配置/)
  s.copyOnline.value = false
  assert.match(await renderAppWithState(s), /纯本机：/)
  assert.deepEqual(calls, [])
})
await mount(site, 'ready', async ({ s, give, calls, queue }) => {
  give('entry', { page: 'start' })
  queue.push({ key: 'login', result: 'network-error' })
  s.copyTeacher.value = 'alice'
  s.copyPassword.value = 'fixture'
  await s.copyAction('login')
  assert.equal(s.copySession.value, null)
  assert.equal(s.context.value.profile.id, 'old')
  assert.deepEqual(calls.map(([key]) => key), ['entry', 'login'])
})
console.log('PASS fresh/offline/upgrade: no inferred upload or import')

await mount(site, 'ready', async ({ s, give, calls, queue }) => {
  s.copyTeacher.value = 'alice'
  s.copyPassword.value = 'fixture'
  give('entry', { page: 'start' })
  give('login', auth)
  await s.copyAction('login')
  s.previewChoice()
  assert.equal(s.reviewMode.value, null)
  s.uploadChoice.value = 'auto'
  s.previewChoice()
  assert.equal(s.reviewMode.value, 'auto')
  s.restoreChoice('unset')
  assert.equal(s.reviewMode.value, null)
  assert.equal(calls.length, 2)
  s.uploadChoice.value = 'manual'
  s.previewChoice()
  const manual = { ...auth, mode: 'manual', ready: true, baseline: 3, revision: 1, body: '树叶' }
  give('choose', manual)
  await s.copyAction('choose')
  assert.equal(calls.at(-1)[1].confirm, true)
  assert.equal(calls.at(-1)[1].mode, 'manual')
  assert.equal(s.copyBody.value, '树叶')
  s.copyBody.value = '本机一'
  give('stage', { ...manual, draft: '本机一' })
  s.stageCopy()
  const pending = { ...manual, pending: 1, next_status: 'pending', body: '本机一',
    versions: [{ local_version: 1, body: '本机一', baseline: 3, op_no: 'O11', status: 'pending' }] }
  give('save', pending)
  await s.copyAction('save')
  assert.deepEqual(calls.at(-1), ['save', { ticket: 'a1', expected: 0, body: '本机一', revision: 1, baseline: 3 }])
  assert.equal(s.copyDirty.value, false)
  s.uploadChoice.value = 'auto'
  s.previewChoice()
  assert.match(await renderAppWithState(s), /当前未传 1 份/)
  s.restoreChoice('manual')
  assert.equal(s.uploadChoice.value, 'manual')
  const delayed = deferred()
  queue.push({ key: 'sync', result: delayed.promise })
  const tick = s.copyAction('sync')
  await waitUntil(() => calls.at(-1)[0] === 'sync', 'sync started')
  s.previewChoice()
  assert.equal(s.reviewMode.value, null)
  s.lockCopy('换号')
  delayed.resolve({ status: 200, body: pending })
  await tick
  assert.equal(s.copySession.value, null)
  assert.equal(s.copyBody.value, '')
  assert.equal(calls.filter(([k]) => k === 'upload').length, 0)
})
console.log('PASS explicit choice/cancel/journal/late reply')

await mount(site, 'ready', async ({ s, give, calls }) => {
  const f = s.enroll.value
  Object.assign(f, { account: 'alice', password: 'fixture', display_name: '同名' })
  give('identity/register', { account_id: 'id-a', status: 'pending' })
  await s.registration.submit('register')
  assert.equal(f.password, '')
  assert.match(f.notice, /等待/)
  f.password = 'fixture'
  give('identity/status', { status: 'approved', classes: [{ class_id: '101', name: '树叶班' }] })
  await s.registration.submit('status')
  assert.equal(f.class_id, '')
  f.password = 'fixture'
  f.class_id = '101'
  give('identity/class', { status: 'active', teacher: '教师A', class_id: '101' })
  await s.registration.submit('class')
  assert.deepEqual(calls[2][1], { account: 'alice', password: 'fixture', class_id: '101' })
  assert.equal(s.copySession.value, null)
  assert.equal(s.context.value.profile.id, 'old')
})
console.log('PASS registration/status/self-selection never open an archive')

{
  const h = new Harness({ fetchImpl: (url, options) => {
    assert.equal(url, '/api/web/register')
    assert.equal(options.credentials, 'same-origin')
    assert.equal(options.headers['X-App-Session'], undefined)
    return jsonResponse({ status: 201, body: { account_id: 'id-a', status: 'pending' } })
  } })
  const r = h.requireFrom('./protectedCopy').useRegistration(true)
  Object.assign(r.form.value, { account: 'alice', password: 'fixture', display_name: '同名' })
  await r.submit('register')
  assert.match(r.form.value.notice, /等待/)
  assert.equal(r.form.value.password, '')
}
console.log('PASS Web registration 201 and same-origin boundary')
