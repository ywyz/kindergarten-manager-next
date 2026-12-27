import { ref } from 'vue'
import { useWebDaily } from './personalDaily'
import {
  GardenError, gardenRequest, gardenSession, listRecoveryRecordRaws, matchesGardenVersion,
  openRecoveryEnvelope, parseWebRecovery, sealRecoveryPayload, sha256Hex, validWebOpNo,
  validateWebIdentity, verifyRecoveryEnvelope, webDomainKey,
  type GardenSession, type WebRecoveryEnvelope, type WebRecoveryGrant, type WebRecoveryPayload,
} from './runtime'

type RecordValue = { rid: string; generation: number; envelope: WebRecoveryEnvelope }
type Bucket = { revision: number; key: number; rows: RecordValue[]; imported: string[] }
type Choice = WebRecoveryPayload & { rid: string }
type Context = {
  session: GardenSession; grant: WebRecoveryGrant; generations: number[]
  live: () => boolean; fence: string
}

// Serialize a page's write with other participating editors. The durable
// compare and branch creation still happen in IndexedDB, after this wait.
function writeTurn(c: Context, fn: () => Promise<void>) {
  const locks = window.navigator?.locks
  return locks ? locks.request(`kg-p26/${c.session.slot}`, { mode: 'exclusive' }, fn) : fn()
}
function ensure(condition: unknown): asserts condition {
  if (!condition) throw new Error('草稿保护未完成')
}

type DeviceKey = { id: string; key: CryptoKey }
const hex64 = (x: unknown): x is string => typeof x === 'string' && /^[0-9a-f]{64}$/.test(x)

// Persist only a non-exportable, sign-only device key and its public handle.
// First-writer wins, including concurrent pairing tabs. Never replace a key
// on an error or a rejected login. Reads reopen the DB after strict commit.
async function deviceRecord(candidate?: DeviceKey): Promise<DeviceKey | undefined> {
  const db = await new Promise<IDBDatabase>((resolve, reject) => {
    const r = indexedDB.open('kg-device', 1)
    r.onupgradeneeded = () => r.result.createObjectStore('keys')
    r.onerror = r.onblocked = () => reject(new Error('设备存储不可用'))
    r.onsuccess = () => resolve(r.result)
  })
  try {
    return await new Promise<DeviceKey | undefined>((resolve, reject) => {
      const tx = db.transaction('keys', 'readwrite', { durability: 'strict' })
      const store = tx.objectStore('keys')
      const read = store.get('browser')
      tx.onabort = () => reject(new Error('设备密钥未保存'))
      tx.oncomplete = () => resolve(read.result)
      read.onsuccess = () => {
        if (read.result === undefined && candidate) store.add(candidate, 'browser')
      }
    })
  } finally { db.close() }
}

async function signingKey(pairing: boolean) {
  let record = await deviceRecord()
  if (record === undefined && pairing) {
    const issued = await gardenRequest('device/new', undefined, {})
    ensure(hex64(issued.key_id) && typeof issued.material === 'string' && issued.material.length === 44)
    const bytes = Uint8Array.from(atob(issued.material), ch => ch.charCodeAt(0))
    delete issued.material
    ensure(bytes.length === 32)
    const key = await crypto.subtle.importKey('raw', bytes, { name: 'HMAC', hash: 'SHA-256' },
      false, ['sign']).finally(() => bytes.fill(0))
    await deviceRecord({ id: issued.key_id, key })
    record = await deviceRecord()
  }
  ensure(record && hex64(record.id) && record.key.type === 'secret' && !record.key.extractable &&
    record.key.algorithm.name === 'HMAC' && record.key.usages.length === 1 && record.key.usages[0] === 'sign')
  return record
}

async function signChallenge(action: string, teacher: string, pairing: string, session?: GardenSession) {
  const record = await signingKey(action === 'login' && !!pairing)
  ensure(!session || session.device_key_id === record.id)
  const { nonce } = await gardenRequest('device/challenge', session,
    { key_id: record.id, action, teacher, pairing })
  ensure(hex64(nonce))
  const message = new TextEncoder().encode('p26-proof-v1:' + nonce)
  const tag = await crypto.subtle.sign('HMAC', record.key, message)
  const signature = Array.from(new Uint8Array(tag), b => b.toString(16).padStart(2, '0')).join('')
  return { key_id: record.id, nonce, signature }
}

function sameAuthority(s: GardenSession, next: GardenSession) {
  return next.account === s.account && next.guard === s.guard && next.slot === s.slot &&
    next.device_key_id === s.device_key_id && next.plan_id === s.plan_id &&
    next.expires_at === s.expires_at && webDomainKey(next.identity) === webDomainKey(s.identity)
}

async function recoveryRequest(action: string, s: GardenSession, live: () => boolean,
    onDispatch?: () => void) {
  const teacher = s.identity.teacher
  const signed = await signChallenge(action, teacher, '', s)
  ensure(live() && Date.now() < s.expires_at)
  onDispatch?.()
  return gardenRequest('recovery/' + action, s, { teacher, device_signature: signed,
    slot: s.slot, key_version: s.key_version, rotation_id: s.rotation_id })
}

// All decisions about ownership are made on the value returned INSIDE a
// serialized readwrite transaction. No renderer snapshot is written back.
async function transact(c: Context, mode: 'enter' | 'read' | 'write' | 'lock',
    change?: (bucket: Bucket) => void): Promise<Bucket> {
  const db = await new Promise<IDBDatabase>((resolve, reject) => {
    const request = indexedDB.open('kg-p26', 1)
    request.onupgradeneeded = () => request.result.createObjectStore('sealed')
    request.onerror = request.onblocked = () => reject(new Error('存储不可用'))
    request.onsuccess = () => resolve(request.result)
  })
  try {
    return await new Promise<Bucket>((resolve, reject) => {
      const tx = db.transaction('sealed', 'readwrite', { durability: 'strict' })
      const store = tx.objectStore('sealed')
      const s = c.session
      const gen = s.identity.session_generation
      const gate = store.get(c.fence)
      const current = store.get(s.slot)
      let result: Bucket
      tx.onabort = () => reject(new Error('暂存事务中止'))
      tx.oncomplete = () => resolve(result)
      current.onsuccess = () => {
        try {
          const previous = gate.result ?? 0
          if (mode === 'lock') {
            if (previous <= gen) store.put(gen + 0.5, c.fence)
            return
          }
          ensure(c.live() && (mode === 'enter' ? previous <= gen : previous === gen))
          result = current.result ?? { revision: 0, key: s.key_version, rows: [], imported: [] }
          const updateKey = !current.result || result.key !== s.key_version
          if (mode === 'enter') {
            ensure(result.key <= s.key_version)
            store.put(gen, c.fence)
            result.key = s.key_version
          }
          ensure(result.key === s.key_version)
          change?.(result)
          if (change || (mode === 'enter' && updateKey)) {
            result.revision++
            store.put(result, s.slot)
          }
        } catch { tx.abort() }
      }
    })
  } finally { db.close() }
}

async function encrypt(c: Context, rid: string, value: WebRecoveryPayload) {
  const id = c.session.identity
  const envelope = await sealRecoveryPayload(c.grant, location.origin, id, value)
  ensure(envelope)
  const verified = await verifyRecoveryEnvelope(c.grant, location.origin, id, envelope)
  ensure(verified && JSON.stringify(verified) === JSON.stringify(value) && c.live())
  return { rid, generation: id.session_generation, envelope }
}

async function open(c: Context, row: RecordValue) {
  ensure(c.generations.includes(row.generation))
  const identity = { ...c.session.identity, session_generation: row.generation }
  const opened = await openRecoveryEnvelope(c.grant, location.origin, identity, row.envelope)
  ensure(opened && c.live())
  return opened
}

async function recover(c: Context): Promise<Choice[]> {
  const s = c.session
  const snapshot = await transact(c, 'enter')
  const legacy = listRecoveryRecordRaws(s.slot)
  ensure(legacy.ok)
  const replacements: RecordValue[] = []
  const imported: string[] = []
  const choices: Choice[] = []
  for (const entry of legacy.entries) {
    const marker = await sha256Hex(entry.raw)
    if (snapshot.imported.includes(marker)) continue
    const envelope = JSON.parse(entry.raw)
    let found = false
    for (const generation of c.generations) {
      const opened = await openRecoveryEnvelope(c.grant, location.origin,
        { ...s.identity, session_generation: generation }, envelope)
      if (!opened) continue
      const rid = crypto.randomUUID()
      replacements.push(await encrypt(c, rid, opened.payload))
      choices.push({ ...opened.payload, rid })
      imported.push(marker)
      found = true
      break
    }
    ensure(found)
  }
  for (const row of snapshot.rows) {
    const { payload, usedOldKey } = await open(c, row)
    choices.push({ ...payload, rid: row.rid })
    if (usedOldKey || row.generation !== s.identity.session_generation)
      replacements.push(await encrypt(c, row.rid, payload))
  }
  if (replacements.length) {
    await transact(c, 'write', bucket => {
      ensure(bucket.revision === snapshot.revision)
      bucket.rows = bucket.rows.filter(row => !replacements.some(r => r.rid === row.rid))
      bucket.rows.push(...replacements)
      bucket.imported.push(...imported)
    })
    const committed = await transact(c, 'read')
    for (const row of replacements) {
      const stored = committed.rows.find(v => v.rid === row.rid)
      ensure(stored && JSON.stringify(stored) === JSON.stringify(row))
      ensure(!(await open(c, stored)).usedOldKey)
    }
  }
  if (s.rotation_id) {
    const final = await transact(c, 'read')
    for (const row of final.rows) ensure(!(await open(c, row)).usedOldKey)
    ensure(c.live())
    const receipt = await recoveryRequest('confirm', s, c.live)
    ensure(receipt.confirmed === true && receipt.key_version === s.key_version)
    c.grant.oldKey?.fill(0)
    delete c.grant.oldKey
  }
  return choices
}

const blank = () => ({ draft: '', op_no: '', baseline: 1, submitted: false, content_fp: '' })
type SaveState = 'unsaved' | 'staged' | 'saving' | 'unconfirmed' | 'saved'
export function useGarden(temporary: boolean) {
  const ui = ref({
    enabled: false, temporary, busy: false, ready: false, risk: false,
    teacher: '', password: '', pairing: '', notice: '', identity: '',
    input: blank(), choices: [] as Choice[], state: 'unsaved' as SaveState,
  })
  const u = ui.value
  let epoch = 0
  let revision = 0
  let context: Context | undefined
  let currentSession: GardenSession | undefined
  let channel: BroadcastChannel | undefined
  let timer: ReturnType<typeof setTimeout> | undefined
  let expiry: ReturnType<typeof setTimeout> | undefined
  let poll: ReturnType<typeof setInterval> | undefined
  let owner = ''
  let lastRaw = ''
  let queue = Promise.resolve()
  let checking: Promise<void> | undefined
  let rotating: { session: GardenSession; id?: string } | undefined

  const daily = useWebDaily(() => currentSession, () => stop('授权已变化，请重新核验'))
  function stop(notice = '') {
    daily.lock()
    epoch++
    revision++
    clearTimeout(timer)
    clearTimeout(expiry)
    clearInterval(poll)
    context?.grant.key.fill(0)
    context?.grant.oldKey?.fill(0)
    context = undefined
    currentSession = undefined
    checking = rotating = undefined
    owner = lastRaw = ''
    u.ready = u.busy = u.risk = false
    u.choices = []
    u.input = blank()
    u.password = u.pairing = u.identity = ''
    u.state = 'unsaved'
    u.notice = notice
  }
  function dispose() {
    stop()
    if (u.enabled) {
      window.removeEventListener('focus', recheck)
      window.removeEventListener('online', recheck)
    }
    channel?.close()
    channel = undefined
  }
  function denied(error: unknown) {
    return error instanceof GardenError && [401, 403].includes(error.status)
  }
  function active(c: Context) {
    if (context !== c) return false
    if (c.live()) return true
    stop('授权到期，请重验本人和设备')
    return false
  }
  // A poll can observe the commit before the initiating POST returns. Pin
  // that transition, but only rotate() may authorize entry after its receipt.
  function observeRotation(s: GardenSession, version: unknown, id: unknown) {
    const pending = rotating
    if (!pending || pending.session !== s || version !== s.key_version + 1 ||
        typeof id !== 'string' || !/^[a-f0-9]{32}$/.test(id) || id === s.rotation_id ||
        (pending.id && pending.id !== id)) return false
    if (!pending.id) {
      pending.id = id
      channel?.postMessage(s.slot)
    }
    return true
  }
  function check(s: GardenSession): Promise<void> {
    if (currentSession !== s || checking) return Promise.resolve()
    const task = checkSession(s).finally(() => { if (checking === task) checking = undefined })
    checking = task
    return task
  }
  async function checkSession(s: GardenSession) {
    try {
      const raw = await gardenRequest('session', s)
      const next = gardenSession(raw)
      if (currentSession !== s) return
      if (!next || !sameAuthority(s, next) || (next.key_version !== s.key_version &&
          !observeRotation(s, next.key_version, next.rotation_id))) {
        stop('授权已变化，请重新核验')
      } else if (raw.personal_schema === 1 && next.key_version === s.key_version) daily.enable(s)
      else if (daily.ui.value.enabled && raw.personal_schema !== 1) daily.lock()
    } catch (e) {
      if (currentSession !== s) return
      if (denied(e)) stop('授权已撤销')
      else u.notice = '联网核验暂不可用，请保留本页输入'
    }
  }
  async function enter(session: GardenSession | null) {
    stop()
    u.enabled = true
    window.addEventListener('focus', recheck)
    window.addEventListener('online', recheck)
    if (!session) return
    const n = epoch
    currentSession = session
    u.busy = true
    try {
      if (!channel && typeof BroadcastChannel !== 'undefined') {
        channel = new BroadcastChannel('kg-p26-session')
        channel.onmessage = event => {
          const s = currentSession
          if (!s) return
          if (event.data === s.slot || (event.data?.kind === 'login' &&
              event.data.generation > s.identity.session_generation)) stop('本设备授权已变化，请重验')
          else void check(s)
        }
      }
      expiry = setTimeout(() => { if (epoch === n) stop('授权已到期') }, session.expires_at - Date.now())
      const identity = session.identity
      u.input.baseline = session.head
      const label = `${identity.site} · ${identity.kindergarten} · ${identity.teacher} · ${identity.class_id} · ${identity.profile_id} · ${identity.device} · ${identity.date}`
      // Temporary pages need neither a recovery key nor any persistent store.
      if (u.temporary || session.device_key_id === null) {
        u.temporary = true
        u.identity = label
        u.busy = false
        u.ready = true
        poll = setInterval(() => void check(session), 1500)
        return
      }
      const raw = await recoveryRequest('authorize', session, () => epoch === n)
      const parsed = parseWebRecovery(raw, Date.now())
      const id = validateWebIdentity(raw.identity)
      const generations = raw.source_generations
      ensure(parsed.kind === 'ok' && id && webDomainKey(id) === webDomainKey(session.identity) &&
        raw.slot === session.slot && raw.expires_at === session.expires_at &&
        raw.key_version === session.key_version && raw.rotation_id === session.rotation_id &&
        !!parsed.grant.oldKey === !!session.rotation_id && Array.isArray(generations) &&
        generations.every(g => Number.isSafeInteger(g) && g > 0 && g <= id.session_generation) &&
        generations.includes(id.session_generation))
      const fence = 'device:' + await sha256Hex(id.device)
      if (epoch !== n) return
      const c: Context = { grant: parsed.grant, session, generations, fence,
        live: () => epoch === n && Date.now() < session.expires_at }
      context = c
      const locks = window.navigator?.locks
      const choices = locks
        ? await locks.request('kg-recover/' + session.slot, { mode: 'exclusive' }, () => recover(c))
        : await recover(c)
      if (!active(c)) return
      const verified = await gardenRequest('session', session)
      const fresh = gardenSession(verified)
      ensure(fresh && sameAuthority(session, fresh) && fresh.key_version === session.key_version &&
        fresh.rotation_id === null)
      if (!active(c)) return
      poll = setInterval(() => void check(session), 1500)
      if (verified.personal_schema === 1) daily.enable(session)
      u.choices = choices
      u.identity = label
      if (choices.length) u.notice = `已核验本人和设备，找到 ${choices.length} 份草稿，请按原操作号和基准选择保留或另存`
      u.busy = false
      u.ready = true
      for (const item of u.choices.filter(x => x.submitted)) {
        if (!active(c)) return
        try {
          const matched = await confirmVersion(c, item)
          if (active(c)) u.notice = matched ? '原号与服务器正文已核对，请选择查看' : '保存结果待确认'
        } catch (e) {
          if (active(c) && denied(e)) stop('授权已撤销')
        }
      }
    } catch {
      if (epoch === n) stop('授权或重新加密未完成，原稿已保留，请重新核验')
    }
  }
  async function login(recheck = false) {
    if (u.busy || u.ready) return
    const n = epoch
    u.busy = true
    const data = { teacher: u.teacher, password: u.password, pairing: u.pairing }
    u.password = u.pairing = ''
    try {
      const signature = recheck || u.temporary ? undefined
        : await signChallenge('login', data.teacher, data.pairing)
      if (epoch !== n) return
      const s = gardenSession(await (recheck ? gardenRequest('session') :
        gardenRequest('login', undefined, { ...data, device_signature: signature })))
      ensure(s && (!signature || s.device_key_id === signature.key_id))
      ensure(recheck || (s.account ?? s.identity.teacher) === data.teacher)
      if (epoch !== n) return
      if (!recheck && typeof BroadcastChannel !== 'undefined') {
        const signal = new BroadcastChannel('kg-p26-session')
        signal.postMessage({ kind: 'login', generation: s.identity.session_generation })
        signal.close()
      }
      await enter(s)
    } catch (error) {
      if (epoch === n) {
        const reasons: Record<string, string> = {
          PERSON_DISABLED: '账号已停用', REVIEW_REQUIRED: '请先核对园方审核状态',
          CLASS_REQUIRED: '请先本人选班', PROFILE_REQUIRED: '没有已授权的档案，未创建新档案',
        }
        stop(error instanceof GardenError && reasons[error.code] || '未通过本人和设备核验')
      }
    }
  }
  async function logout() {
    if (daily.ui.value.dirty || daily.ui.value.busy) { u.notice = '日期记录尚未核对，请保留本页'; return }
    const c = context
    const s = currentSession
    if (!s || (u.risk && !window.confirm('本页输入尚未暂存，仍要退出吗？'))) return
    stop('已锁定，正在撤销会话')
    const n = epoch
    channel?.postMessage(s.slot)
    if (c) void transact(c, 'lock').catch(() => undefined)
    try {
      const answer = await gardenRequest('logout', s, {})
      ensure(answer.revoked === true)
      if (epoch === n) u.notice = '已退出本设备会话'
    } catch { if (epoch === n) u.notice = '本页已锁定，服务器退出未确认' }
  }
  async function rotate() {
    if (daily.risk()) return
    const c = context
    if (!c || !active(c) || u.risk || u.busy || u.temporary) return
    const s = c.session
    u.busy = true
    revision++
    clearTimeout(timer)
    try {
      const receipt = await recoveryRequest('rotate', s, c.live, () => { rotating = { session: s } })
      if (!active(c)) return
      const id = validateWebIdentity(receipt.identity)
      ensure(id && webDomainKey(id) === webDomainKey(s.identity) && receipt.slot === s.slot &&
        receipt.expires_at === s.expires_at && observeRotation(s, receipt.key_version, receipt.rotation_id))
      const parsed = parseWebRecovery(receipt, Date.now())
      ensure(parsed.kind === 'ok')
      try {
        ensure(parsed.grant.oldKey?.every((b, i) => b === c.grant.key[i]) &&
          parsed.grant.key.some((b, i) => b !== c.grant.key[i]))
      } finally {
        parsed.grant.key.fill(0)
        parsed.grant.oldKey?.fill(0)
      }
      const next = gardenSession(await gardenRequest('session', s))
      if (!active(c)) return
      ensure(next && sameAuthority(s, next) && next.key_version === receipt.key_version &&
        next.rotation_id === receipt.rotation_id)
      // Drain even a pre-dispatch poll: a late denial must win before enter
      // replaces the context. Never wait on a different login's checks.
      while (active(c) && checking) await checking
      if (!active(c)) return
      await enter(next)
    } catch { if (active(c)) stop('换钥未完成，请重验，原件已保留') }
  }
  function stage(c: Context, submitted: boolean) {
    const r = ++revision
    const input = { ...u.input, submitted }
    const valid = () => c.live() && revision === r
    const job = queue.then(async () => {
      ensure(valid() && input.draft && input.draft.length <= 100000 &&
        (!input.op_no || validWebOpNo(input.op_no)) &&
        Number.isSafeInteger(input.baseline) && input.baseline > 0)
      input.content_fp = await sha256Hex(input.draft)
      ensure(valid())
      if (!owner) owner = crypto.randomUUID()
      const rid = owner
      const row = await encrypt(c, rid, input)
      ensure(valid())
      await writeTurn(c, async () => {
        const signing = await signingKey(false)
        ensure(signing.id === c.session.device_key_id)
        ensure(valid())
        await transact(c, 'write', bucket => {
          ensure(valid())
          const index = bucket.rows.findIndex(x => x.rid === rid)
          if (index < 0) {
            ensure(!lastRaw)
            bucket.rows.push(row)
          } else {
            ensure(JSON.stringify(bucket.rows[index]) === lastRaw)
            bucket.rows[index] = row
          }
        })
      })
      if (!c.live() || owner !== rid) return
      lastRaw = JSON.stringify(row)
      const read = await transact(c, 'read')
      ensure(JSON.stringify(read.rows.find(x => x.rid === rid)) === lastRaw && valid())
      u.input = input
      u.risk = false
      u.state = submitted ? 'unconfirmed' : 'staged'
      u.notice = ''
    })
    queue = job.catch(() => undefined)
    return job
  }
  function edit() {
    if (u.temporary && currentSession && u.ready) {
      u.risk = !!u.input.draft
      return
    }
    const c = context
    if (!c || !active(c) || u.busy || u.input.submitted) return
    const r = ++revision
    clearTimeout(timer)
    u.state = 'unsaved'
    u.risk = !!u.input.draft
    if (!u.risk || u.temporary) return
    timer = setTimeout(() => {
      if (revision !== r || !active(c)) return
      void stage(c, false).catch(() => {
        if (active(c) && revision === r + 1) u.notice = '暂存失败，请保留本页输入，勿关闭或刷新'
      })
    }, 180)
  }
  async function confirmVersion(c: Context, input: WebRecoveryPayload, receipt?: Record<string, unknown>) {
    const s = c.session
    ensure(active(c) && validWebOpNo(input.op_no))
    const answer = receipt ?? await gardenRequest(`pending-operations/${input.op_no}`, s)
    if (!active(c) || !matchesGardenVersion(answer, s, input, false)) return false
    const body = await gardenRequest(`daily-plans/${s.plan_id}/versions/${input.baseline + 1}`, s)
    if (!active(c) || !matchesGardenVersion(body, s, input, true)) return false
    const fresh = gardenSession(await gardenRequest('session', s))
    if (!active(c)) return false
    if (!fresh || fresh.guard !== s.guard || fresh.slot !== s.slot || fresh.key_version !== s.key_version ||
        fresh.plan_id !== s.plan_id || webDomainKey(fresh.identity) !== webDomainKey(s.identity)) {
      stop('会话已变化，保存结果须重新核对')
      return false
    }
    return fresh.head >= input.baseline + 1
  }
  async function submit(query = false) {
    const c = context
    if (!c || !active(c) || u.busy || u.temporary || !validWebOpNo(u.input.op_no) ||
        query !== u.input.submitted || !u.input.draft) return
    clearTimeout(timer)
    u.busy = true
    try {
      if (!query) await stage(c, true)
      if (!active(c)) return
      const p = { ...u.input }
      const s = c.session
      u.state = 'saving'
      const receipt = query ? undefined : await gardenRequest('daily-plans/versions', s, {
        identity: s.identity, plan_id: s.plan_id, key_version: s.key_version,
        baseline: p.baseline, body: p.draft, content_fp: p.content_fp, op_no: p.op_no,
      })
      if (!active(c)) return
      const saved = await confirmVersion(c, p, receipt)
      if (!active(c)) return
      u.state = saved ? 'saved' : 'unconfirmed'
      u.notice = saved ? `已核对版本 ${p.baseline + 1}` : '请继续按原号核对，不会自动重发'
    } catch (e) {
      if (!active(c)) return
      if (denied(e)) { stop('授权已撤销'); return }
      u.state = u.input.submitted ? 'unconfirmed' : 'unsaved'
      u.notice = e instanceof GardenError && e.status === 409
        ? '版本或操作号冲突，已保留原稿' : u.input.submitted ? '请按原号核对' : '暂存失败，未提交正文'
    } finally { if (context === c) u.busy = false }
  }
  function discard() {
    if (u.busy || !currentSession || (context && !active(context)) ||
        !window.confirm('放弃本页当前输入？已暂存原件和待核操作会保留。')) return
    revision++
    clearTimeout(timer)
    owner = lastRaw = ''
    u.input = { ...blank(), baseline: currentSession.head }
    u.risk = false
    u.state = 'unsaved'
    u.notice = '已放弃本页输入，已暂存原件仍可重开查看'
  }
  function choose(item: Choice, copy: boolean) {
    const c = context
    if (u.busy || !c || !active(c) || u.input.draft ||
        !u.choices.includes(item) || (copy && item.submitted)) return
    const { draft, op_no, baseline, submitted, content_fp } = item
    u.input = { draft, op_no, baseline, submitted, content_fp }
    owner = lastRaw = ''
    u.state = submitted ? 'unconfirmed' : 'unsaved'
    if (copy) { edit(); return }
    if (submitted) { void submit(true); return }
    // The chooser may predate another renderer's edit. Keep the selected
    // text protected by the leave guard until the original is verified again.
    const selected = ++revision
    u.risk = true
    void (async () => {
      try {
        const stored = (await transact(c, 'read')).rows.find(row => row.rid === item.rid)
        ensure(stored)
        const { payload } = await open(c, stored)
        ensure(payload.draft === draft && payload.op_no === op_no && payload.baseline === baseline &&
          payload.content_fp === content_fp && payload.submitted === submitted)
        if (selected !== revision || !active(c)) return
        u.risk = false
        u.state = 'staged'
        u.notice = '已核对本设备原稿，继续编辑将另存新稿'
      } catch {
        if (selected === revision && active(c)) u.notice = '原件已变化或不可读，请保留本页输入并重新核验'
      }
    })()
  }
  function recheck() {
    const c = context
    if (!c) {
      if (currentSession) void check(currentSession)
      return
    }
    void check(c.session).then(() => {
      if (active(c) && u.state === 'unconfirmed' && u.input.submitted) void submit(true)
    })
  }
  return { ui, daily, enter, login, logout, rotate, edit, choose, discard, submit, dispose }
}
