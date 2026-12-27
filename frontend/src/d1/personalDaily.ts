import { ref } from 'vue'
import { GardenError, gardenRequest, gardenSession, sha256Hex, webDomainKey, type GardenSession } from './runtime'

export type DailyEvent = {
  schema: 1; date: string; plan_id: string; version: number; baseline: number; result_version: number
  position: number; op_no: string; content_fp: string; kind: 'upsert' | 'delete'; status: 'matched'; body?: string
}
export type LocalDaily = {
  ticket: string; revision: number; verified_at: number; verify_due_at: number; expires_at: number
  date: string; plan_id: string | null; baseline: number; body: string; op_no: string | null
  status: string; deleted: boolean; remote: DailyEvent | null; position: number; more: boolean
  pending: boolean; draft: boolean; offline: boolean; unresolved?: boolean
}
export const dailyLabels: Record<string, string> = {
  pending: '本机已保存，待上传', confirmed: '已确认原号与正文', conflict: '版本冲突，保留双方内容',
  unknown: '结果未决，仅按原号核对', failed: '提交被拒，保留本机版本', draft: '输入已保护，尚未保存',
  empty: '尚无本机记录', received: '已取回',
}
export function validDay(day: string) {
  return typeof day === 'string' && /^\d{4}-\d\d-\d\d$/.test(day) && !day.startsWith('0000') && Number.isFinite(Date.parse(day)) &&
    new Date(day).toISOString().slice(0, 10) === day
}
function ensure(ok: unknown): asserts ok {
  if (!ok) throw Error('日期记录核对失败')
}
const positive = (v: number) => Number.isSafeInteger(v) && v > 0
async function validate(value: unknown, receipt = false) {
  const row = value as DailyEvent
  const body = !receipt && row.kind === 'upsert'
  const fields = 'schema date plan_id version baseline result_version position op_no content_fp kind status'.split(' ')
  if (body) fields.push('body')
  ensure(Object.keys(row).sort().join(',') === fields.sort().join(',') && row.schema === 1 &&
    row.status === 'matched' && validDay(row.date) && typeof row.plan_id === 'string' && /^[a-f0-9]{32}$/.test(row.plan_id) &&
    positive(row.version) && row.result_version === row.version && row.baseline === row.version - 1 &&
    positive(row.position) && typeof row.op_no === 'string' && /^[A-Za-z0-9][A-Za-z0-9_-]{0,31}$/.test(row.op_no) &&
    (row.kind === 'upsert' || row.kind === 'delete'))
  if (body) ensure(typeof row.body === 'string' && row.body && Array.from(row.body).length <= 100000)
  if (!receipt) ensure(await sha256Hex(row.body ?? '') === row.content_fp)
  return row
}

// In-page only. A locked page can recover its own unconfirmed input after
// authenticating the same device and stable domain, never from browser storage.
function blank() {
  return { date: '', loaded: '', body: '', op: '', baseline: 0, plan: null as string | null,
    status: '', notice: '', dirty: false, remote: null as DailyEvent | null }
}
export function useWebDaily(session: () => GardenSession | undefined, revoke: () => void) {
  const ui = ref({ ...blank(), enabled: false, busy: false })
  const u = ui.value
  let parked: { key: string; input: ReturnType<typeof blank> } | undefined
  let generation = 0
  let owner = ''
  const risk = () => !!parked || u.dirty || u.busy
  function lock() {
    generation++
    if (owner && u.dirty) parked = { key: owner, input: { ...u, remote: null } }
    owner = ''
    Object.assign(u, blank(), { enabled: false, busy: false })
  }
  function enable(s: GardenSession) {
    if (session() !== s || u.enabled) return
    const key = JSON.stringify([s.slot, s.account, s.device_key_id, s.plan_id,
      webDomainKey({ ...s.identity, session_generation: 0 })])
    if (parked && parked.key !== key) return
    owner = key
    if (parked) {
      Object.assign(u, parked.input, { busy: false, notice: '已恢复本页输入，请核对原号与版本' })
      parked = undefined
    }
    u.enabled = true
  }
  function edit() {
    if (!u.enabled || u.busy || u.status === 'unknown' || u.status === 'conflict') return
    u.op = ''
    u.dirty = true
    u.status = 'draft'
    u.notice = '输入仅留本页，请勿关闭或刷新'
  }
  async function run(action: 'pull' | 'save' | 'lookup') {
    const s = session()
    if (!s || !u.enabled || u.busy) return
    const day = u.date
    if (!validDay(day) || day === s.identity.date) { u.notice = '请选择原工作日以外的有效日期'; return }
    if (u.dirty && day !== u.loaded) return
    if (action === 'save' && u.status === 'unknown') return
    const n = generation
    const live = () => n === generation && session() === s && Date.now() < s.expires_at
    async function verify() {
      ensure(s && live())
      const raw = await gardenRequest('session', s)
      const fresh = gardenSession(raw)
      ensure(live())
      if (!fresh || raw.personal_schema !== 1 || fresh.slot !== s.slot || fresh.guard !== s.guard ||
          fresh.account !== s.account || fresh.expires_at !== s.expires_at || fresh.key_version !== s.key_version ||
          fresh.device_key_id !== s.device_key_id || fresh.plan_id !== s.plan_id ||
          webDomainKey(fresh.identity) !== webDomainKey(s.identity)) {
        revoke()
        throw Error('授权已变化')
      }
    }
    u.busy = true
    u.notice = ''
    try {
      await verify()
      let sent: DailyEvent | undefined
      if (action === 'save') {
        ensure(u.loaded === day && u.dirty && u.status === 'draft' && !u.op && u.body &&
          u.remote?.kind !== 'delete' && Array.from(u.body).length <= 100000)
        const content_fp = await sha256Hex(u.body)
        ensure(live())
        u.op = crypto.randomUUID().replace(/-/g, '')
        u.status = 'unknown'
        const answer = await gardenRequest('personal/daily/versions', s, { schema: 1, identity: s.identity,
          key_version: s.key_version, date: day, plan_id: u.plan, baseline: u.baseline, op_no: u.op, body: u.body, content_fp })
        sent = await validate(answer, true)
      }
      ensure(live())
      if (u.status === 'unknown') {
        const answer = await gardenRequest('personal/operations/' + u.op, s)
        ensure(live())
        if (answer.schema === 1 && answer.status === 'unknown') { u.notice = '原号尚未确认，不会重发'; return }
        const r = await validate(answer, true)
        const equal = (x: DailyEvent) => (Object.keys(r) as (keyof DailyEvent)[]).every(k => r[k] === x[k])
        ensure(live() && (!sent || equal(sent)) && r.kind === 'upsert' && r.op_no === u.op && r.date === day &&
          r.baseline === u.baseline && (!u.plan || r.plan_id === u.plan) && r.plan_id !== s.plan_id)
        const body = await validate(await gardenRequest(`personal/daily/${r.plan_id}/versions/${r.version}`, s))
        ensure(live() && equal(body) && body.body === u.body)
        await verify()
        ensure(live())
        Object.assign(u, { remote: body, plan: r.plan_id, baseline: r.version, status: 'confirmed', dirty: false })
        return
      }
      // Fresh scan for an explicit read. Commit the selected head only after
      // a complete consistent prefix and a final authorization check.
      let cursor = '', epoch = '', position = 0, reset = false
      const heads = new Map<string, DailyEvent>()
      const operations = new Set<string>(), plans = new Set<string>()
      for (;;) {
        ensure(live())
        let page: Record<string, unknown>
        try {
          page = await gardenRequest('personal/changes?limit=20' + (cursor ? '&cursor=' + cursor : ''), s)
        } catch (error) {
          if (reset || !cursor || !(error instanceof GardenError) || error.status !== 410 || error.code !== 'CURSOR_EXPIRED') throw error
          await verify()
          reset = true
          cursor = epoch = ''
          position = 0
          heads.clear()
          operations.clear()
          plans.clear()
          continue
        }
        ensure(live() && Object.keys(page).sort().join(',') === 'epoch,has_more,items,next_cursor,schema' &&
          page.schema === 1 && typeof page.epoch === 'string' && page.epoch && (!epoch || epoch === page.epoch) &&
          typeof page.has_more === 'boolean' && Array.isArray(page.items) && page.items.length <= 20 &&
          (!page.has_more || page.items.length) && typeof page.next_cursor === 'string' &&
          /^[a-zA-Z0-9._~-]+$/.test(page.next_cursor) && (!page.items.length || cursor !== page.next_cursor))
        epoch = page.epoch
        cursor = page.next_cursor
        for (const item of page.items) {
          const row = await validate(item)
          const prior = heads.get(row.date)
          ensure(live() && !operations.has(row.op_no) && (prior || !plans.has(row.plan_id)) &&
            row.position > position && row.baseline === (prior?.version ?? 0) &&
            (row.date === s.identity.date) === (row.plan_id === s.plan_id) &&
            (row.kind !== 'delete' || (prior && row.date !== s.identity.date)) &&
            (!prior || (prior.kind === 'upsert' && prior.plan_id === row.plan_id)))
          operations.add(row.op_no)
          plans.add(row.plan_id)
          heads.set(row.date, row)
          position = row.position
        }
        await verify()
        if (!page.has_more) break
      }
      ensure(live())
      const head = heads.get(day) ?? null
      if (day === u.loaded && u.remote) {
        const old = u.remote
        ensure(head && head.plan_id === old.plan_id && head.version >= old.version &&
          (head.version !== old.version || (head.content_fp === old.content_fp && head.kind === old.kind &&
            head.op_no === old.op_no && head.position === old.position)))
      }
      if (u.dirty) {
        if ((head?.version ?? 0) !== u.baseline || (head?.plan_id ?? null) !== u.plan) u.status = 'conflict'
      } else {
        Object.assign(u, blank(), { date: day, loaded: day, baseline: head?.version ?? 0,
          plan: head?.plan_id ?? null, body: head?.body ?? '', status: head ? 'received' : 'empty' })
      }
      u.remote = head
    } catch (error) {
      if (n !== generation) return
      if (!live() || (error instanceof GardenError && ([401, 403].includes(error.status) || error.code === 'GRANT_CHANGED'))) {
        revoke()
        return
      }
      if (error instanceof GardenError && error.status === 409 && ['OP_CONFLICT', 'VERSION_CONFLICT'].includes(error.code)) {
        u.status = 'conflict'
        u.notice = '保留本页原稿，取回园所版本对照'
      } else u.notice = '核验未完成，保留本页输入与原号，请勿关闭'
    } finally { if (n === generation) u.busy = false }
  }
  return { ui, risk, lock, enable, edit, run }
}
