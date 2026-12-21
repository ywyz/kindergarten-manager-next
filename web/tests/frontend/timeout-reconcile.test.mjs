import test from 'node:test'
import assert from 'node:assert/strict'
import { createHttpWebApi } from '../../frontend/src/api/client.ts'
import { createPlanController } from '../../frontend/src/core/controller.ts'
import {
  canEditContent,
  createInitialState,
  isDirty,
  statusInfo,
} from '../../frontend/src/core/state.ts'
import { FakeBackend, createFakeFetch, makeIdGenerator } from './fake-api.mjs'

function targetOf(path) {
  const parts = path.split('/')
  return {
    class_id: decodeURIComponent(parts[2] ?? ''),
    term_id: decodeURIComponent(parts[4] ?? ''),
    week_start: decodeURIComponent(parts[5] ?? ''),
  }
}

function hangingBodyResponse(init) {
  return {
    ok: true,
    status: 200,
    text: () =>
      new Promise((resolve, reject) => {
        const signal = init?.signal
        if (!signal) return
        if (signal.aborted) {
          reject(new DOMException('Aborted', 'AbortError'))
          return
        }
        signal.addEventListener('abort', () => reject(new DOMException('Aborted', 'AbortError')), {
          once: true,
        })
      }),
  }
}

function setup(backend, intercept) {
  const harness = createFakeFetch(backend, intercept)
  const api = createHttpWebApi({ fetchImpl: harness.fetchImpl, timeoutMs: 18 })
  const state = createInitialState('edit')
  const controller = createPlanController({
    state,
    api,
    initialMode: 'edit',
    newId: makeIdGenerator(0),
    today: () => '2026-12-21',
  })
  return { harness, state, controller }
}

test('保存响应体挂起超时：保留原编号先查回执，核实已生效后只记一次保存', async () => {
  const backend = new FakeBackend()
  let hungSave = false
  const { harness, state, controller } = setup(backend, async (call) => {
    if (call.method === 'POST' && call.path.endsWith('/save') && !hungSave) {
      hungSave = true
      backend.saveWeek(call.browser, call.headers['X-CSRF-Token'], targetOf(call.path), call.body)
      return hangingBodyResponse(call.init)
    }
    return undefined
  })

  await controller.login('join-lin')
  controller.editDayField(0, 'morning_talk_topic', '响应体挂起时的输入')
  await controller.save()

  const savePosts = harness.calls.filter((c) => c.method === 'POST' && c.path.endsWith('/save'))
  assert.equal(savePosts.length, 1)
  const opGets = harness.calls.filter((c) => c.method === 'GET' && c.path.includes('/operations/'))
  assert.equal(opGets.length, 1)
  assert.equal(opGets[0].path.endsWith(savePosts[0].body.request_id), true)

  assert.equal(backend.getWeekRecord(targetOf(savePosts[0].path)).version, 1)
  assert.equal(state.week.version, 1)
  assert.equal(state.pending, null)
  assert.equal(isDirty(state), false)
  assert.equal(statusInfo(state).label, '已保存 · v1')
  assert.equal(state.notice.kind, 'success')
  assert.match(state.notice.message, /已核实：保存成功/)
  assert.equal(state.draft.days[0].morning_talk_topic, '响应体挂起时的输入')
})

test('保存响应体挂起且原操作 404：不误报成功，保留草稿并可显式重新保存', async () => {
  const backend = new FakeBackend()
  let hungSave = false
  const { harness, state, controller } = setup(backend, async (call) => {
    if (call.method === 'POST' && call.path.endsWith('/save') && !hungSave) {
      hungSave = true
      return hangingBodyResponse(call.init)
    }
    return undefined
  })

  await controller.login('join-lin')
  controller.editDayField(0, 'morning_talk_topic', '未生效的超时输入')
  await controller.save()

  const savePosts = harness.calls.filter((c) => c.method === 'POST' && c.path.endsWith('/save'))
  assert.equal(savePosts.length, 1)
  const opGets = harness.calls.filter((c) => c.method === 'GET' && c.path.includes('/operations/'))
  assert.equal(opGets.length, 1)
  assert.equal(opGets[0].path.endsWith(savePosts[0].body.request_id), true)

  assert.equal(backend.getWeekRecord(targetOf(savePosts[0].path)), null)
  assert.equal(state.week.version, 0)
  assert.equal(state.pending, null)
  assert.equal(state.conflict, null)
  assert.equal(state.draft.days[0].morning_talk_topic, '未生效的超时输入')
  assert.equal(isDirty(state), true)
  assert.equal(statusInfo(state).label, '有未保存修改')
  assert.equal(state.notice.kind, 'info')
  assert.match(state.notice.message, /未生效/)
  assert.doesNotMatch(state.notice.message, /已保存|保存成功/)
  assert.equal(canEditContent(state), true)

  await controller.save()
  assert.equal(state.week.version, 1)
  assert.equal(backend.getWeekRecord(targetOf(savePosts[0].path)).version, 1)
  assert.equal(isDirty(state), false)
  assert.equal(state.notice.kind, 'success')
  assert.equal(
    harness.calls.filter((c) => c.method === 'POST' && c.path.endsWith('/save')).length,
    2,
  )
})

test('确认响应体挂起超时：查原操作拿回确认快照，不重复确认', async () => {
  const backend = new FakeBackend()
  let hungConfirm = false
  const { harness, state, controller } = setup(backend, async (call) => {
    if (call.method === 'POST' && call.path.endsWith('/confirm') && !hungConfirm) {
      hungConfirm = true
      backend.confirmWeek(call.browser, call.headers['X-CSRF-Token'], targetOf(call.path), call.body)
      return hangingBodyResponse(call.init)
    }
    return undefined
  })

  await controller.login('join-lin')
  controller.editDayField(0, 'morning_talk_topic', '确认前保存')
  await controller.save()
  await controller.confirm()

  const confirmPosts = harness.calls.filter((c) => c.method === 'POST' && c.path.endsWith('/confirm'))
  assert.equal(confirmPosts.length, 1)
  const opGets = harness.calls.filter((c) => c.method === 'GET' && c.path.includes('/operations/'))
  assert.equal(opGets.length, 1)
  assert.equal(opGets[0].path.endsWith(confirmPosts[0].body.request_id), true)

  assert.equal(state.pending, null)
  assert.equal(state.week.version, 1)
  assert.equal(state.week.confirmations.length, 1)
  assert.equal(backend.confirmations.length, 1)
  assert.ok(state.lastConfirmed)
  assert.equal(state.lastConfirmed.id, backend.confirmations[0].confirmation_id)
  assert.equal(state.notice.kind, 'success')
  assert.match(state.notice.message, /已核实：确认成功/)
})

test('回执查询也失败：保留原编号与输入、不自动重发，手动重查成功', async () => {
  const backend = new FakeBackend()
  let hungSave = false
  let opOffline = true
  const { harness, state, controller } = setup(backend, async (call) => {
    if (call.method === 'POST' && call.path.endsWith('/save') && !hungSave) {
      hungSave = true
      backend.saveWeek(call.browser, call.headers['X-CSRF-Token'], targetOf(call.path), call.body)
      return hangingBodyResponse(call.init)
    }
    if (call.method === 'GET' && call.path.includes('/operations/') && opOffline) {
      return {
        ok: false,
        status: 503,
        text: async () => JSON.stringify({ detail: '暂不可用' }),
      }
    }
    return undefined
  })

  await controller.login('join-lin')
  controller.editDayField(0, 'morning_talk_topic', '断网重查的输入')
  await controller.save()

  assert.equal(state.pending.kind, 'save')
  assert.equal(state.pending.phase, 'unknown')
  const requestId = state.pending.request_id
  assert.equal(state.week.version, 0)
  assert.equal(canEditContent(state), false)
  await controller.save()
  assert.equal(
    harness.calls.filter((c) => c.method === 'POST' && c.path.endsWith('/save')).length,
    1,
  )

  opOffline = false
  await controller.reconcilePending()
  assert.equal(state.pending, null)
  assert.equal(state.week.version, 1)
  assert.equal(state.draft.days[0].morning_talk_topic, '断网重查的输入')
  const opGets = harness.calls.filter((c) => c.method === 'GET' && c.path.includes('/operations/'))
  assert.equal(opGets.length, 2)
  assert.equal(opGets.every((c) => c.path.endsWith(requestId)), true)
  assert.equal(
    harness.calls.filter((c) => c.method === 'POST' && c.path.endsWith('/save')).length,
    1,
  )
})
