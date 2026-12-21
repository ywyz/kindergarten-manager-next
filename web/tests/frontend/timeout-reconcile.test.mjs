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
import { FakeBackend, makeIdGenerator } from './fake-api.mjs'

function toResponse(result) {
  if (result.ok) {
    return {
      ok: true,
      status: 200,
      text: async () => JSON.stringify(result.data),
    }
  }
  const status = result.error.kind === 'http' ? result.error.status : 500
  return {
    ok: false,
    status,
    text: async () => JSON.stringify({ detail: result.error.message }),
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

/** 用真实 HttpWebApi + 可控 fetch 适配 FakeBackend，验证“响应头已到、响应体挂起”的端到端超时恢复。 */
function createHarness(backend, intercept) {
  const calls = []
  const fetchImpl = async (url, init = {}) => {
    const method = init.method ?? 'GET'
    const headers = init.headers ?? {}
    const token = (headers.Authorization || '').replace(/^Bearer\s+/i, '')
    const body = init.body ? JSON.parse(init.body) : undefined
    const path = url.replace('/api/web', '')
    const call = { method, path, token, body }
    const index = calls.push(call) - 1
    const custom = intercept ? await intercept({ ...call, index, init }) : undefined
    if (custom) return custom
    if (method === 'POST' && path === '/session') return toResponse(backend.createSession(body.teacher))
    if (method === 'DELETE' && path === '/session') return toResponse(backend.deleteSession(token))
    if (method === 'GET' && path.includes('/operations/')) {
      return toResponse(backend.getOperation(token, decodeURIComponent(path.split('/operations/')[1])))
    }
    if (method === 'GET' && path.includes('/confirmations/')) {
      return toResponse(
        backend.getConfirmation(token, decodeURIComponent(path.split('/confirmations/')[1])),
      )
    }
    if (method === 'GET' && path.startsWith('/classes/')) return toResponse(backend.getWeek(token))
    if (method === 'POST' && path.endsWith('/save')) return toResponse(backend.saveWeek(token, body))
    if (method === 'POST' && path.endsWith('/confirm')) return toResponse(backend.confirmWeek(token, body))
    return { ok: false, status: 404, text: async () => JSON.stringify({ detail: '未找到' }) }
  }
  return { fetchImpl, calls }
}

function setup(backend, intercept) {
  const harness = createHarness(backend, intercept)
  const api = createHttpWebApi({ fetchImpl: harness.fetchImpl, timeoutMs: 18 })
  const state = createInitialState('edit')
  const controller = createPlanController({
    state,
    api,
    initialMode: 'edit',
    newId: makeIdGenerator(0),
  })
  return { harness, state, controller }
}

test('响应体挂起超时：保留原编号先查回执，查回已生效结果后只记一次保存', async () => {
  const backend = new FakeBackend()
  let hungSave = false
  const { harness, state, controller } = setup(backend, async ({ method, path, token, body, init }) => {
    if (method === 'POST' && path.endsWith('/save') && !hungSave) {
      hungSave = true
      backend.saveWeek(token, body) // 模拟服务端已保存，但响应体没有返回
      return hangingBodyResponse(init)
    }
    return undefined
  })

  await controller.selectTeacher('a')
  controller.editDayField(0, 'morning_talk_topic', '响应体挂起时的输入')
  await controller.save()

  const savePosts = harness.calls.filter((c) => c.method === 'POST' && c.path.endsWith('/save'))
  assert.equal(savePosts.length, 1)
  const opGets = harness.calls.filter((c) => c.method === 'GET' && c.path.includes('/operations/'))
  assert.equal(opGets.length, 1)
  assert.equal(opGets[0].path.endsWith(savePosts[0].body.request_id), true)

  assert.equal(backend.week.version, 2)
  assert.equal(state.week.version, 2)
  assert.equal(state.pending, null)
  assert.equal(isDirty(state), false)
  assert.equal(statusInfo(state).label, '已保存 · v2')
  assert.equal(state.notice.kind, 'success')
  assert.match(state.notice.message, /已核实：保存成功/)
  assert.equal(state.draft.days[0].morning_talk_topic, '响应体挂起时的输入')
})

test('响应体挂起超时且原操作查不到（404）：不误报已保存，保留草稿并可显式重新保存', async () => {
  const backend = new FakeBackend()
  let hungSave = false
  const { harness, state, controller } = setup(backend, async ({ method, path, init }) => {
    if (method === 'POST' && path.endsWith('/save') && !hungSave) {
      hungSave = true
      // 不调用后端：模拟请求未到达/未生效，同时响应头后卡住
      return hangingBodyResponse(init)
    }
    return undefined
  })

  await controller.selectTeacher('a')
  controller.editDayField(0, 'morning_talk_topic', '未生效的超时输入')
  await controller.save()

  const savePosts = harness.calls.filter((c) => c.method === 'POST' && c.path.endsWith('/save'))
  assert.equal(savePosts.length, 1)
  const opGets = harness.calls.filter((c) => c.method === 'GET' && c.path.includes('/operations/'))
  assert.equal(opGets.length, 1)
  assert.equal(opGets[0].path.endsWith(savePosts[0].body.request_id), true)

  assert.equal(backend.week.version, 1)
  assert.equal(state.week.version, 1)
  assert.equal(state.pending, null)
  assert.equal(state.conflict, null)
  assert.equal(state.draft.days[0].morning_talk_topic, '未生效的超时输入')
  assert.equal(isDirty(state), true)
  assert.equal(statusInfo(state).label, '有未保存修改')
  assert.equal(state.notice.kind, 'info')
  assert.match(state.notice.message, /未生效/)
  assert.doesNotMatch(state.notice.message, /已保存|保存成功/)
  assert.equal(canEditContent(state), true)

  // 用户确认“未生效”后显式再次保存，才真正写入服务
  await controller.save()
  assert.equal(state.week.version, 2)
  assert.equal(backend.week.version, 2)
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
  const { harness, state, controller } = setup(backend, async ({ method, path, token, body, init }) => {
    if (method === 'POST' && path.endsWith('/confirm') && !hungConfirm) {
      hungConfirm = true
      backend.confirmWeek(token, body) // 服务端已生成确认快照，但响应体挂起
      return hangingBodyResponse(init)
    }
    return undefined
  })

  await controller.selectTeacher('a')
  await controller.confirm()

  const confirmPosts = harness.calls.filter((c) => c.method === 'POST' && c.path.endsWith('/confirm'))
  assert.equal(confirmPosts.length, 1)
  const opGets = harness.calls.filter((c) => c.method === 'GET' && c.path.includes('/operations/'))
  assert.equal(opGets.length, 1)
  assert.equal(opGets[0].path.endsWith(confirmPosts[0].body.request_id), true)

  assert.equal(state.pending, null)
  assert.equal(state.week.version, 1)
  assert.equal(state.week.confirmations.length, 1)
  assert.equal(backend.week.confirmations.length, 1)
  assert.ok(state.lastConfirmed)
  assert.equal(state.lastConfirmed.id, backend.week.confirmations[0].confirmation_id)
  assert.equal(state.notice.kind, 'success')
  assert.match(state.notice.message, /已核实：确认成功/)
})

test('响应体挂起超时且回执查询也失败：保留原编号，不自动重发，可手动重查成功', async () => {
  const backend = new FakeBackend()
  let hungSave = false
  let opOffline = true
  const { harness, state, controller } = setup(backend, async ({ method, path, token, body, init }) => {
    if (method === 'POST' && path.endsWith('/save') && !hungSave) {
      hungSave = true
      backend.saveWeek(token, body)
      return hangingBodyResponse(init)
    }
    if (method === 'GET' && path.includes('/operations/') && opOffline) {
      return { ok: false, status: 503, text: async () => JSON.stringify({ detail: '暂不可用' }) }
    }
    return undefined
  })

  await controller.selectTeacher('a')
  controller.editDayField(0, 'morning_talk_topic', '断网重查的输入')
  await controller.save()

  assert.equal(state.pending.kind, 'save')
  assert.equal(state.pending.phase, 'unknown')
  const requestId = state.pending.request_id
  assert.equal(state.week.version, 1)
  assert.equal(canEditContent(state), false)
  await controller.save()
  assert.equal(
    harness.calls.filter((c) => c.method === 'POST' && c.path.endsWith('/save')).length,
    1,
  )

  opOffline = false
  await controller.reconcilePending()
  assert.equal(state.pending, null)
  assert.equal(state.week.version, 2)
  assert.equal(state.draft.days[0].morning_talk_topic, '断网重查的输入')
  const opGets = harness.calls.filter((c) => c.method === 'GET' && c.path.includes('/operations/'))
  assert.equal(opGets.length, 2)
  assert.equal(opGets.every((c) => c.path.endsWith(requestId)), true)
  assert.equal(
    harness.calls.filter((c) => c.method === 'POST' && c.path.endsWith('/save')).length,
    1,
  )
})
