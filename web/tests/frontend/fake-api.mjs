const UUID_RE = /^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$/i
const GAME_KEYS = ['collective_1', 'collective_2', 'free_choice_1', 'focus_area']
const DAY_KEYS = ['date', 'morning_talk_topic', 'group_activity_theme']

export const FAKE = {
  school: '青松幼儿园',
  terms: {
    first: {
      term_id: '22222222-0000-4000-8000-000000000001',
      name: '2026 学年第一学期',
      start_date: '2026-08-31',
      end_date: '2027-01-29',
    },
    second: {
      term_id: '22222222-0000-4000-8000-000000000002',
      name: '2026 学年第二学期',
      start_date: '2027-02-22',
      end_date: '2027-06-25',
    },
  },
  classes: {
    pine: { class_id: '33333333-0000-4000-8000-000000000001', display_name: '松果班' },
    maple: { class_id: '33333333-0000-4000-8000-000000000002', display_name: '枫叶班' },
  },
  teachers: {
    lin: {
      teacher_id: '11111111-0000-4000-8000-000000000001',
      name: '林老师',
      class_id: '33333333-0000-4000-8000-000000000001',
      classOptions: ['33333333-0000-4000-8000-000000000001'],
    },
    chen: {
      teacher_id: '11111111-0000-4000-8000-000000000002',
      name: '陈老师',
      class_id: '33333333-0000-4000-8000-000000000001',
      classOptions: ['33333333-0000-4000-8000-000000000001'],
    },
    su: {
      teacher_id: '11111111-0000-4000-8000-000000000003',
      name: '苏老师',
      class_id: null,
      classOptions: [
        '33333333-0000-4000-8000-000000000001',
        '33333333-0000-4000-8000-000000000002',
      ],
    },
    zhou: {
      teacher_id: '11111111-0000-4000-8000-000000000004',
      name: '周老师',
      class_id: '33333333-0000-4000-8000-000000000002',
      classOptions: ['33333333-0000-4000-8000-000000000002'],
    },
  },
  codes: {
    'join-lin': 'lin',
    'resume-lin': 'lin',
    'join-chen': 'chen',
    'join-su': 'su',
    'join-zhou': 'zhou',
  },
}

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

function isRecord(value) {
  return value !== null && typeof value === 'object' && !Array.isArray(value)
}

function sameKeys(obj, keys) {
  if (!isRecord(obj)) return false
  const actual = Object.keys(obj).sort()
  const expected = [...keys].sort()
  return actual.length === expected.length && actual.every((k, i) => k === expected[i])
}

function pad2(value) {
  return String(value).padStart(2, '0')
}

function isoFromMs(ms) {
  const d = new Date(ms)
  return `${d.getUTCFullYear()}-${pad2(d.getUTCMonth() + 1)}-${pad2(d.getUTCDate())}`
}

function parseIso(iso) {
  const m = /^(\d{4})-(\d{2})-(\d{2})$/.exec(String(iso))
  if (!m) return null
  const year = Number(m[1])
  const month = Number(m[2])
  const day = Number(m[3])
  const ms = Date.UTC(year, month - 1, day)
  const d = new Date(ms)
  if (d.getUTCFullYear() !== year || d.getUTCMonth() !== month - 1 || d.getUTCDate() !== day) return null
  return ms
}

function addDays(iso, delta) {
  return isoFromMs(parseIso(iso) + delta * 86400000)
}

function isMonday(iso) {
  const ms = parseIso(iso)
  return ms !== null && new Date(ms).getUTCDay() === 1
}

export function weekDates(weekStart) {
  if (!isMonday(weekStart)) return null
  return [0, 1, 2, 3, 4].map((offset) => addDays(weekStart, offset))
}

function termWeeks(term) {
  const startMs = parseIso(term.start_date)
  const endMs = parseIso(term.end_date)
  if (startMs === null || endMs === null || startMs > endMs) return []
  let cursor = addDays(term.start_date, -((new Date(startMs).getUTCDay() + 6) % 7))
  if (cursor < term.start_date) cursor = addDays(cursor, 7)
  const weeks = []
  while (addDays(cursor, 4) <= term.end_date) {
    weeks.push(cursor)
    cursor = addDays(cursor, 7)
  }
  return weeks
}

function isWeekInTerm(term, weekStart) {
  return isMonday(weekStart) && termWeeks(term).includes(weekStart)
}

export function emptyContent(weekStart = '2026-12-21') {
  const dates = weekDates(weekStart) || []
  return {
    days: dates.map((date) => ({ date, morning_talk_topic: '', group_activity_theme: '' })),
    games: { collective_1: null, collective_2: null, free_choice_1: null, focus_area: null },
  }
}

export function makeInitialContent(weekStart = '2026-12-21') {
  const d = weekDates(weekStart)
  return {
    days: [
      { date: d[0], morning_talk_topic: '', group_activity_theme: '语言活动《冬天的风》' },
      { date: d[1], morning_talk_topic: '冬天里的小动物怎样过冬？', group_activity_theme: '美术活动《暖暖的围巾》' },
      { date: d[2], morning_talk_topic: '今天你穿了几件衣服？', group_activity_theme: '科学活动《冰块的秘密》' },
      { date: d[3], morning_talk_topic: '冬天的水果有哪些？', group_activity_theme: '音乐活动《小雪人跳舞》' },
      { date: d[4], morning_talk_topic: '周末的冬日小计划', group_activity_theme: '' },
    ],
    games: {
      collective_1: { name: '小雪花飘飘', date: d[1] },
      collective_2: null,
      free_choice_1: { name: '建构区：冬日小屋', date: null },
      focus_area: null,
    },
  }
}

export function makeInitialWeek(weekStart = '2026-12-21', overrides = {}) {
  return {
    class_id: FAKE.classes.pine.class_id,
    term_id: FAKE.terms.first.term_id,
    week_start: weekStart,
    class_name: '松果班',
    term_name: FAKE.terms.first.name,
    version: 1,
    content: makeInitialContent(weekStart),
    confirmations: [],
    ...overrides,
  }
}

function readContent(raw, weekStart) {
  const dates = weekDates(weekStart)
  if (!dates) throw new Error(`bad weekStart ${weekStart}`)
  const rawDays = Array.isArray(raw?.days) ? raw.days : []
  const dayMap = new Map()
  for (const item of rawDays) {
    if (!isRecord(item) || typeof item.date !== 'string' || !dates.includes(item.date)) continue
    dayMap.set(item.date, {
      morning_talk_topic: typeof item.morning_talk_topic === 'string' ? item.morning_talk_topic : '',
      group_activity_theme: typeof item.group_activity_theme === 'string' ? item.group_activity_theme : '',
    })
  }
  const days = dates.map((date) => {
    const existing = dayMap.get(date)
    return {
      date,
      morning_talk_topic: existing ? existing.morning_talk_topic : '',
      group_activity_theme: existing ? existing.group_activity_theme : '',
    }
  })
  const rawGames = isRecord(raw?.games) ? raw.games : {}
  const games = {}
  for (const key of GAME_KEYS) {
    const entry = rawGames[key]
    if (!isRecord(entry)) {
      games[key] = null
      continue
    }
    const name = typeof entry.name === 'string' ? entry.name : ''
    const date = typeof entry.date === 'string' && dates.includes(entry.date) ? entry.date : null
    games[key] = name.trim() === '' && date === null ? null : { name, date }
  }
  return { days, games }
}

function parseSaveContent(raw, weekStart) {
  const dates = weekDates(weekStart)
  if (!sameKeys(raw, ['days', 'games'])) return { error: '周计划字段不合法' }
  if (!Array.isArray(raw.days) || raw.days.length !== 5) return { error: 'days 必须为五天' }
  const days = []
  for (let i = 0; i < 5; i += 1) {
    const day = raw.days[i]
    if (!sameKeys(day, DAY_KEYS)) return { error: '日项字段不合法' }
    if (day.date !== dates[i]) return { error: '日项日期无效' }
    if (typeof day.morning_talk_topic !== 'string' || day.morning_talk_topic.length > 2000) {
      return { error: '晨谈话题无效' }
    }
    if (typeof day.group_activity_theme !== 'string' || day.group_activity_theme.length > 2000) {
      return { error: '集体活动主题无效' }
    }
    days.push({
      date: day.date,
      morning_talk_topic: day.morning_talk_topic.trim(),
      group_activity_theme: day.group_activity_theme.trim(),
    })
  }
  if (!sameKeys(raw.games, GAME_KEYS)) return { error: '游戏槽字段不合法' }
  const games = {}
  for (const key of GAME_KEYS) {
    const entry = raw.games[key]
    if (entry === null) {
      games[key] = null
      continue
    }
    if (!sameKeys(entry, ['name', 'date'])) return { error: '游戏字段不合法' }
    if (typeof entry.name !== 'string' || entry.name.trim() === '' || entry.name.trim().length > 200) {
      return { error: '游戏名称无效' }
    }
    if (!(entry.date === null || dates.includes(entry.date))) return { error: '游戏日期无效' }
    games[key] = { name: entry.name.trim(), date: entry.date }
  }
  return { content: { days, games } }
}

function targetKey(target) {
  return `${target.class_id}|${target.term_id}|${target.week_start}`
}

function ok(data) {
  return { ok: true, data: deepClone(data) }
}

function httpError(status, message) {
  return { ok: false, error: { kind: 'http', status, message } }
}

let uidCounter = 0
function nextUuid(prefix) {
  uidCounter += 1
  return `${prefix}-0000-4000-8000-${String(uidCounter).padStart(12, '0')}`
}

function summaryOf(record) {
  return {
    confirmation_id: record.confirmation_id,
    confirmation_version: record.confirmation_version,
    version: record.version,
    confirmed_by: record.confirmed_by,
    confirmed_at: record.confirmed_at,
  }
}

export class FakeBackend {
  constructor() {
    this.terms = deepClone(Object.values(FAKE.terms))
    this.classes = Object.fromEntries(
      Object.values(FAKE.classes).map((row) => [row.class_id, deepClone(row)]),
    )
    this.reset()
  }

  reset() {
    this.teachers = deepClone(FAKE.teachers)
    this.codes = { ...FAKE.codes }
    this.sessions = new Map()
    this.weeks = new Map()
    this.confirmations = []
    this.confirmationsById = new Map()
    this.operations = new Map()
    this.clock = Date.parse('2026-12-21T08:00:00+08:00')
    this.confirmationSeq = 0
    this.requests = []
  }

  expireSessions() {
    this.sessions.clear()
  }

  rebindTeacher(teacherKey, classId) {
    const teacher = this.teachers[teacherKey]
    teacher.class_id = classId
    if (classId === null) {
      teacher.classOptions = [FAKE.classes.pine.class_id, FAKE.classes.maple.class_id]
    } else if (!teacher.classOptions.includes(classId)) {
      teacher.classOptions.push(classId)
    }
  }

  seedWeek(target, version, content) {
    const normalized = readContent(content, target.week_start)
    this.weeks.set(targetKey(target), { version, content: normalized })
  }

  getWeekRecord(target) {
    return this.weeks.get(targetKey(target)) || null
  }

  findTerm(termId) {
    return this.terms.find((term) => term.term_id === termId) || null
  }

  contextOf(session) {
    const teacher = this.teachers[session.teacherKey]
    const classRow = teacher.class_id ? this.classes[teacher.class_id] : null
    return {
      teacher_id: teacher.teacher_id,
      name: teacher.name,
      school: FAKE.school,
      class_id: teacher.class_id,
      class_name: classRow ? classRow.display_name : null,
      classes: teacher.classOptions.map((id) => ({
        class_id: id,
        display_name: this.classes[id].display_name,
      })),
      terms: teacher.class_id ? deepClone(this.terms) : [],
      csrf: session.csrf,
    }
  }

  auth(browser, csrf, requireCsrf = true) {
    const session = browser.sessionId ? this.sessions.get(browser.sessionId) : null
    if (!session) return { error: httpError(401, '会话已过期，请重新登录。') }
    if (requireCsrf && csrf !== session.csrf) {
      return { error: httpError(403, '会话状态已变化，请刷新页面后重试。') }
    }
    const teacher = this.teachers[session.teacherKey]
    if (!teacher) return { error: httpError(401, '会话已过期，请重新登录。') }
    return { session, teacher }
  }

  login(browser, code) {
    if (typeof code !== 'string' || code.trim() === '') return httpError(422, '请输入测试码')
    const key = this.codes[code.trim()]
    if (!key) return httpError(401, '测试码无效或已过期')
    const session = {
      id: nextUuid('50000000'),
      csrf: `csrf-${nextUuid('60000000')}`,
      teacherKey: key,
    }
    this.sessions.set(session.id, session)
    browser.sessionId = session.id
    return ok(this.contextOf(session))
  }

  getSession(browser) {
    const auth = this.auth(browser, undefined, false)
    if (auth.error) return auth.error
    return ok(this.contextOf(auth.session))
  }

  logout(browser, csrf) {
    const auth = this.auth(browser, csrf)
    if (auth.error) return auth.error
    this.sessions.delete(auth.session.id)
    browser.sessionId = null
    return ok(undefined)
  }

  selectClass(browser, csrf, classId) {
    const auth = this.auth(browser, csrf)
    if (auth.error) return auth.error
    this.requests.push({ method: 'PUT', path: '/me/class', body: { class_id: classId } })
    const teacher = auth.teacher
    if (teacher.class_id !== null) return httpError(409, '班级已绑定，不能更换')
    if (!teacher.classOptions.includes(classId)) return httpError(422, '所选班级无效')
    teacher.class_id = classId
    return ok(this.contextOf(auth.session))
  }

  resolveTarget(browser, csrf, target) {
    const auth = this.auth(browser, csrf)
    if (auth.error) return auth
    if (
      !isRecord(target) ||
      typeof target.class_id !== 'string' ||
      typeof target.term_id !== 'string' ||
      typeof target.week_start !== 'string'
    ) {
      return { error: httpError(422, '目标参数无效') }
    }
    const teacher = auth.teacher
    if (!teacher.class_id || target.class_id !== teacher.class_id) {
      return { error: httpError(403, '没有权限访问该班级') }
    }
    const term = this.findTerm(target.term_id)
    if (!term) return { error: httpError(404, '没有找到该学期') }
    if (!isWeekInTerm(term, target.week_start)) return { error: httpError(422, '周次不在学期范围内') }
    return {
      ...auth,
      target: deepClone(target),
      term,
      key: targetKey(target),
      classRow: this.classes[target.class_id],
    }
  }

  latestConfirmation(key) {
    const list = this.confirmations.filter((item) => item.targetKey === key)
    list.sort((a, b) => b.confirmation_version - a.confirmation_version)
    return list[0] || null
  }

  weekPayload(info, entry) {
    const version = entry ? entry.version : 0
    const content = readContent(entry ? entry.content : null, info.target.week_start)
    const latest = this.latestConfirmation(info.key)
    return {
      class_id: info.target.class_id,
      term_id: info.target.term_id,
      week_start: info.target.week_start,
      class_name: info.classRow.display_name,
      term_name: info.term.name,
      version,
      content,
      confirmations: latest ? [summaryOf(latest)] : [],
    }
  }

  snapshotOf(record) {
    return {
      ...summaryOf(record),
      content: readContent(record.content, record.week_start),
    }
  }

  getWeek(browser, csrf, target) {
    const info = this.resolveTarget(browser, csrf, target)
    if (info.error) return info.error
    this.requests.push({ method: 'GET', path: 'W', target: info.target })
    return ok(this.weekPayload(info, this.weeks.get(info.key)))
  }

  saveWeek(browser, csrf, target, body) {
    const info = this.resolveTarget(browser, csrf, target)
    if (info.error) return info.error
    this.requests.push({ method: 'POST', path: 'W/save', target: info.target, body: deepClone(body) })
    if (!sameKeys(body, ['request_id', 'expected_version', 'content'])) {
      return httpError(422, '保存请求字段不合法')
    }
    if (typeof body.request_id !== 'string' || !UUID_RE.test(body.request_id)) {
      return httpError(422, 'request_id 必须为 UUID')
    }
    if (!Number.isInteger(body.expected_version) || body.expected_version < 0) {
      return httpError(422, 'expected_version 必须为非负整数')
    }
    const parsed = parseSaveContent(body.content, info.target.week_start)
    if (parsed.error) return httpError(422, parsed.error)
    const payload = {
      request_id: body.request_id,
      expected_version: body.expected_version,
      content: parsed.content,
    }
    const existing = this.operations.get(body.request_id)
    if (existing) {
      if (
        existing.actor === info.teacher.teacher_id &&
        existing.kind === 'save' &&
        existing.targetKey === info.key &&
        deepEqual(existing.payload, payload)
      ) {
        return ok(existing.result)
      }
      return httpError(409, '请求编号已被使用或请求内容不一致')
    }
    const currentVersion = this.weeks.get(info.key)?.version ?? 0
    if (body.expected_version !== currentVersion) return httpError(409, '版本冲突：线上内容已更新')
    const nextVersion = currentVersion + 1
    this.weeks.set(info.key, { version: nextVersion, content: parsed.content })
    const result = this.weekPayload(info, this.weeks.get(info.key))
    this.operations.set(body.request_id, {
      actor: info.teacher.teacher_id,
      kind: 'save',
      targetKey: info.key,
      payload,
      result: deepClone(result),
    })
    return ok(result)
  }

  confirmWeek(browser, csrf, target, body) {
    const info = this.resolveTarget(browser, csrf, target)
    if (info.error) return info.error
    this.requests.push({ method: 'POST', path: 'W/confirm', target: info.target, body: deepClone(body) })
    if (!sameKeys(body, ['request_id', 'expected_version'])) return httpError(422, '确认请求字段不合法')
    if (typeof body.request_id !== 'string' || !UUID_RE.test(body.request_id)) {
      return httpError(422, 'request_id 必须为 UUID')
    }
    if (!Number.isInteger(body.expected_version) || body.expected_version < 0) {
      return httpError(422, 'expected_version 必须为非负整数')
    }
    const payload = { request_id: body.request_id, expected_version: body.expected_version }
    const existingOp = this.operations.get(body.request_id)
    if (existingOp) {
      if (
        existingOp.actor === info.teacher.teacher_id &&
        existingOp.kind === 'confirm' &&
        existingOp.targetKey === info.key &&
        deepEqual(existingOp.payload, payload)
      ) {
        return ok(existingOp.result)
      }
      return httpError(409, '请求编号已被使用或请求内容不一致')
    }
    const entry = this.weeks.get(info.key)
    if (!entry || entry.version <= 0) return httpError(409, '该周还没有可保存的确认版本')
    if (body.expected_version !== entry.version) return httpError(409, '版本冲突：线上内容已更新')

    const existingConfirmation = this.confirmations.find(
      (item) => item.targetKey === info.key && item.version === entry.version,
    )
    let record
    if (existingConfirmation) {
      record = existingConfirmation
    } else {
      const maxVersion = this.confirmations
        .filter((item) => item.targetKey === info.key)
        .reduce((max, item) => Math.max(max, item.confirmation_version), 0)
      this.confirmationSeq += 1
      this.clock += 60000
      record = {
        targetKey: info.key,
        class_id: info.target.class_id,
        term_id: info.target.term_id,
        week_start: info.target.week_start,
        confirmation_id: `40000000-0000-4000-8000-${String(this.confirmationSeq).padStart(12, '0')}`,
        confirmation_version: maxVersion + 1,
        version: entry.version,
        confirmed_by: info.teacher.name,
        confirmed_at: new Date(this.clock).toISOString(),
        content: deepClone(entry.content),
      }
      this.confirmations.push(record)
      this.confirmationsById.set(record.confirmation_id, record)
    }
    const snapshot = this.snapshotOf(record)
    this.operations.set(body.request_id, {
      actor: info.teacher.teacher_id,
      kind: 'confirm',
      targetKey: info.key,
      payload,
      result: deepClone(snapshot),
    })
    return ok(snapshot)
  }

  getConfirmation(browser, csrf, target, confirmationId) {
    const info = this.resolveTarget(browser, csrf, target)
    if (info.error) return info.error
    this.requests.push({ method: 'GET', path: 'W/confirmations', target: info.target, id: confirmationId })
    const record = this.confirmationsById.get(confirmationId)
    if (!record || record.targetKey !== info.key) return httpError(404, '没有找到该确认版本')
    return ok(this.snapshotOf(record))
  }

  getOperation(browser, csrf, target, requestId) {
    const info = this.resolveTarget(browser, csrf, target)
    if (info.error) return info.error
    this.requests.push({ method: 'GET', path: 'W/operations', target: info.target, id: requestId })
    const op = this.operations.get(requestId)
    if (!op || op.actor !== info.teacher.teacher_id || op.targetKey !== info.key) {
      return httpError(404, '未找到原操作记录')
    }
    return ok({ kind: op.kind, result: deepClone(op.result) })
  }
}

export function createFakeBrowser(backend) {
  const browser = { sessionId: null }
  const api = {
    login: async (code) => backend.login(browser, code),
    getSession: async () => backend.getSession(browser),
    logout: async (csrf) => backend.logout(browser, csrf),
    selectClass: async (csrf, classId) => backend.selectClass(browser, csrf, classId),
    getWeek: async (csrf, target) => backend.getWeek(browser, csrf, target),
    saveWeek: async (csrf, target, body) => backend.saveWeek(browser, csrf, target, body),
    confirmWeek: async (csrf, target, body) => backend.confirmWeek(browser, csrf, target, body),
    getConfirmation: async (csrf, target, id) => backend.getConfirmation(browser, csrf, target, id),
    getOperation: async (csrf, target, id) => backend.getOperation(browser, csrf, target, id),
  }
  return { api, browser }
}

function responseFromResult(result) {
  if (result.ok) {
    if (result.data === undefined) {
      return { ok: true, status: 204, text: async () => '' }
    }
    const text = JSON.stringify(result.data)
    return { ok: true, status: 200, text: async () => text }
  }
  const status = result.error.kind === 'http' ? result.error.status : 500
  const text = JSON.stringify({ detail: result.error.message })
  return { ok: false, status, text: async () => text }
}

/** 模拟同源 fetch：浏览器 Cookie 保存在闭包，拦截器可返回自定义响应或改写调用。 */
export function createFakeFetch(backend, intercept) {
  const browser = { sessionId: null }
  const calls = []
  const fetchImpl = async (url, init = {}) => {
    const method = init.method ?? 'GET'
    const headers = init.headers ?? {}
    const rawBody = init.body
    const body = typeof rawBody === 'string' ? JSON.parse(rawBody) : undefined
    const csrf = headers['X-CSRF-Token']
    const call = {
      method,
      url,
      path: url.startsWith('/api/web') ? url.slice('/api/web'.length) : url,
      headers,
      body,
      credentials: init.credentials,
      cache: init.cache,
      redirect: init.redirect,
      init,
    }
    calls.push(call)
    if (intercept) {
      const custom = await intercept({ ...call, browser })
      if (custom) return custom
    }
    const path = call.path

    if (method === 'POST' && path === '/session') {
      return responseFromResult(backend.login(browser, body?.code))
    }
    if (method === 'GET' && path === '/session') {
      return responseFromResult(backend.getSession(browser))
    }
    if (method === 'DELETE' && path === '/session') {
      return responseFromResult(backend.logout(browser, csrf))
    }
    if (method === 'PUT' && path === '/me/class') {
      return responseFromResult(backend.selectClass(browser, csrf, body?.class_id))
    }
    if (path.startsWith('/classes/')) {
      const parts = path.split('/')
      const target = {
        class_id: decodeURIComponent(parts[2] ?? ''),
        term_id: decodeURIComponent(parts[4] ?? ''),
        week_start: decodeURIComponent(parts[5] ?? ''),
      }
      const rest = parts.slice(6)
      if (rest.length === 0 && method === 'GET') {
        return responseFromResult(backend.getWeek(browser, csrf, target))
      }
      if (rest.length === 1 && rest[0] === 'save' && method === 'POST') {
        return responseFromResult(backend.saveWeek(browser, csrf, target, body))
      }
      if (rest.length === 1 && rest[0] === 'confirm' && method === 'POST') {
        return responseFromResult(backend.confirmWeek(browser, csrf, target, body))
      }
      if (rest.length === 2 && rest[0] === 'confirmations' && method === 'GET') {
        return responseFromResult(
          backend.getConfirmation(browser, csrf, target, decodeURIComponent(rest[1])),
        )
      }
      if (rest.length === 2 && rest[0] === 'operations' && method === 'GET') {
        return responseFromResult(
          backend.getOperation(browser, csrf, target, decodeURIComponent(rest[1])),
        )
      }
    }
    return responseFromResult(httpError(404, '未找到接口'))
  }
  return { fetchImpl, calls, browser }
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
