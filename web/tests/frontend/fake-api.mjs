import { WEEK_DATES, WEEK_DAYS } from '../../frontend/src/core/constants.ts'

export function deepClone(value) {
  return value === undefined ? undefined : JSON.parse(JSON.stringify(value))
}

export function deepEqual(a, b) {
  if (a === b) return true
  if (a === null || b === null || typeof a !== 'object' || typeof b !== 'object') return false
  if (Array.isArray(a) !== Array.isArray(b)) return false
  if (Array.isArray(a)) {
    if (a.length !== b.length) return false
    return a.every((item, i) => deepEqual(item, b[i]))
  }
  const ka = Object.keys(a).sort()
  const kb = Object.keys(b).sort()
  if (ka.length !== kb.length) return false
  if (ka.some((k, i) => k !== kb[i])) return false
  return ka.every((k) => deepEqual(a[k], b[k]))
}

export function makeInitialContent() {
  return {
    days: [
      { date: '2026-12-21', morning_talk_topic: '', group_activity_theme: '语言活动《冬天的风》' },
      { date: '2026-12-22', morning_talk_topic: '冬天里的小动物怎样过冬？', group_activity_theme: '美术活动《暖暖的围巾》' },
      { date: '2026-12-23', morning_talk_topic: '今天你穿了几件衣服？', group_activity_theme: '科学活动《冰块的秘密》' },
      { date: '2026-12-24', morning_talk_topic: '冬天的水果有哪些？', group_activity_theme: '音乐活动《小雪人跳舞》' },
      { date: '2026-12-25', morning_talk_topic: '周末的冬日小计划', group_activity_theme: '' },
    ],
    games: {
      collective_1: { name: '小雪花飘飘', date: '2026-12-22' },
      collective_2: null,
      free_choice_1: { name: '建构区：冬日小屋', date: null },
      focus_area: null,
    },
  }
}

export function makeInitialWeek() {
  return {
    class_id: 'sun-1',
    term_id: 'autumn-26',
    week_start: '2026-12-21',
    class_name: '中一班',
    term_name: '2026 学年第一学期',
    version: 1,
    content: makeInitialContent(),
    confirmations: [],
  }
}

function httpError(status, message) {
  return { ok: false, error: { kind: 'http', status, message } }
}

function ok(data) {
  return { ok: true, data }
}

function isPlainObject(v) {
  return v !== null && typeof v === 'object' && !Array.isArray(v)
}

function sameKeys(obj, keys) {
  if (!isPlainObject(obj)) return false
  const actual = Object.keys(obj).sort()
  const expected = [...keys].sort()
  return actual.length === expected.length && actual.every((k, i) => k === expected[i])
}

const GAME_KEYS = ['collective_1', 'collective_2', 'free_choice_1', 'focus_area']
const UUID_RE = /^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$/i

function validateContentStrict(content) {
  if (!sameKeys(content, ['days', 'games'])) return '正文只能包含 days 与 games'
  if (!Array.isArray(content.days) || content.days.length !== 5) return 'days 必须为五项'
  for (let i = 0; i < 5; i += 1) {
    const d = content.days[i]
    if (!sameKeys(d, ['date', 'morning_talk_topic', 'group_activity_theme'])) return 'day 字段不合法'
    if (d.date !== WEEK_DATES[i]) return 'day 日期无效'
    if (typeof d.morning_talk_topic !== 'string' || d.morning_talk_topic.length > 2000) return '晨谈话题无效'
    if (typeof d.group_activity_theme !== 'string' || d.group_activity_theme.length > 2000) return '集体活动主题无效'
  }
  if (!sameKeys(content.games, GAME_KEYS)) return 'games 字段不合法'
  for (const key of GAME_KEYS) {
    const entry = content.games[key]
    if (entry === null) continue
    if (!sameKeys(entry, ['name', 'date'])) return 'game 字段不合法'
    if (typeof entry.name !== 'string' || entry.name.trim() === '' || entry.name.length > 200) return '游戏名称无效'
    if (!(entry.date === null || WEEK_DATES.includes(entry.date))) return '游戏日期无效'
  }
  return null
}

export class FakeBackend {
  constructor() {
    this.reset()
  }

  reset() {
    this.names = { a: '林老师', b: '陈老师', c: '周老师', d: '吴老师' }
    this.sessions = new Map()
    this.week = makeInitialWeek()
    this.operations = new Map()
    this.snapshots = new Map()
    this.tokenSeq = 0
    this.confirmationSeq = 0
    this.clock = Date.parse('2026-12-21T08:00:00+08:00')
    this.requests = []
  }

  createSession(teacher) {
    this.requests.push({ method: 'POST', path: '/session', body: { teacher } })
    if (!(teacher in this.names)) return httpError(422, '教师身份无效')
    const key = teacher === 'c' || teacher === 'd' ? teacher : teacher
    const token = `tok-${key}-${++this.tokenSeq}`
    this.sessions.set(token, { teacher: key, name: this.names[key] })
    return ok({
      token,
      teacher: key,
      name: this.names[key],
      school: '向日葵幼儿园',
      class_name: '中一班',
    })
  }

  session(token) {
    return this.sessions.get(token) || null
  }

  expireSessions() {
    this.sessions.clear()
  }

  deleteSession(token) {
    this.requests.push({ method: 'DELETE', path: '/session', token })
    this.sessions.delete(token)
    return ok(undefined)
  }

  authorize(token) {
    const sess = this.sessions.get(token)
    if (!sess) return { error: httpError(401, '会话无效') }
    if (sess.teacher === 'c' || sess.teacher === 'd') return { error: httpError(403, '无权访问该班级') }
    return { session: sess }
  }

  getWeek(token) {
    this.requests.push({ method: 'GET', path: 'W', token })
    const auth = this.authorize(token)
    if (auth.error) return auth.error
    return ok(deepClone(this.week))
  }

  saveWeek(token, body) {
    this.requests.push({ method: 'POST', path: 'W/save', token, body: deepClone(body) })
    const auth = this.authorize(token)
    if (auth.error) return auth.error
    if (!sameKeys(body, ['request_id', 'expected_version', 'content'])) return httpError(422, '保存请求字段不合法')
    if (typeof body.request_id !== 'string' || !UUID_RE.test(body.request_id)) return httpError(422, 'request_id 必须为 UUID')
    if (!Number.isInteger(body.expected_version)) return httpError(422, 'expected_version 必须为整数')
    const existing = this.operations.get(body.request_id)
    if (existing) {
      if (existing.teacher !== auth.session.teacher) return httpError(403, '不能复用他人的请求编号')
      if (existing.kind === 'save' && deepEqual(existing.payload, body)) {
        return ok(deepClone(existing.result))
      }
      return httpError(409, '请求编号已被使用')
    }
    if (body.expected_version !== this.week.version) return httpError(409, '版本冲突：线上内容已更新')
    const invalid = validateContentStrict(body.content)
    if (invalid) return httpError(422, invalid)
    this.week.version += 1
    this.week.content = deepClone(body.content)
    this.operations.set(body.request_id, {
      teacher: auth.session.teacher,
      kind: 'save',
      payload: deepClone(body),
      result: deepClone(this.week),
    })
    return ok(deepClone(this.week))
  }

  confirmWeek(token, body) {
    this.requests.push({ method: 'POST', path: 'W/confirm', token, body: deepClone(body) })
    const auth = this.authorize(token)
    if (auth.error) return auth.error
    if (!sameKeys(body, ['request_id', 'expected_version'])) return httpError(422, '确认请求字段不合法')
    if (typeof body.request_id !== 'string' || !UUID_RE.test(body.request_id)) return httpError(422, 'request_id 必须为 UUID')
    if (!Number.isInteger(body.expected_version)) return httpError(422, 'expected_version 必须为整数')
    const existing = this.operations.get(body.request_id)
    if (existing) {
      if (existing.teacher !== auth.session.teacher) return httpError(403, '不能复用他人的请求编号')
      if (existing.kind === 'confirm' && deepEqual(existing.payload, body)) {
        return ok(deepClone(existing.result))
      }
      return httpError(409, '请求编号已被使用')
    }
    if (body.expected_version !== this.week.version) return httpError(409, '版本冲突：只能确认已保存的最新版本')
    if (this.week.confirmations.some((c) => c.version === this.week.version)) {
      return httpError(409, '该草稿版本已确认')
    }
    this.confirmationSeq += 1
    this.clock += 60_000
    const summary = {
      confirmation_id: `conf-${this.confirmationSeq}`,
      confirmation_version: this.confirmationSeq,
      version: this.week.version,
      confirmed_by: auth.session.name,
      confirmed_at: new Date(this.clock).toISOString(),
    }
    const snapshot = { ...summary, content: deepClone(this.week.content) }
    this.snapshots.set(summary.confirmation_id, snapshot)
    this.week.confirmations.unshift({ ...summary })
    this.operations.set(body.request_id, {
      teacher: auth.session.teacher,
      kind: 'confirm',
      payload: deepClone(body),
      result: deepClone(snapshot),
    })
    return ok(deepClone(snapshot))
  }

  getConfirmation(token, confirmationId) {
    this.requests.push({ method: 'GET', path: `W/confirmations/${confirmationId}`, token })
    const auth = this.authorize(token)
    if (auth.error) return auth.error
    const snap = this.snapshots.get(confirmationId)
    if (!snap) return httpError(404, '未找到确认快照')
    return ok(deepClone(snap))
  }

  getOperation(token, requestId) {
    this.requests.push({ method: 'GET', path: `W/operations/${requestId}`, token })
    const auth = this.authorize(token)
    if (auth.error) return auth.error
    const op = this.operations.get(requestId)
    if (!op) return httpError(404, '未找到操作记录')
    if (op.teacher !== auth.session.teacher) return httpError(403, '仅原操作者可以查询')
    return ok({ kind: op.kind, result: deepClone(op.result) })
  }
}

/** 将 FakeBackend 包装为 WebApi；可随时替换方法以注入故障。 */
export function createFakeApi(backend) {
  const api = {
    createSession: async (teacher) => backend.createSession(teacher),
    deleteSession: async (token) => backend.deleteSession(token),
    getWeek: async (token) => backend.getWeek(token),
    saveWeek: async (token, body) => backend.saveWeek(token, body),
    confirmWeek: async (token, body) => backend.confirmWeek(token, body),
    getConfirmation: async (token, id) => backend.getConfirmation(token, id),
    getOperation: async (token, id) => backend.getOperation(token, id),
  }
  return api
}

export function unknownError(reason = 'network', message = '网络连接失败或已中断，未收到服务响应。') {
  return { ok: false, error: { kind: 'unknown', reason, message } }
}

export function deferred() {
  let resolve
  let reject
  const promise = new Promise((res, rej) => {
    resolve = res
    reject = rej
  })
  return { promise, resolve, reject }
}

export function makeIdGenerator(prefix = 0) {
  let n = prefix
  return () => {
    n += 1
    return `00000000-0000-4000-8000-${String(n).padStart(12, '0')}`
  }
}

export { WEEK_DATES, WEEK_DAYS }
