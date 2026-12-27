import { ref } from 'vue'
import { apiPost } from './client'
import { gardenRequest } from './runtime'

export type Mode = 'unset' | 'local' | 'manual' | 'auto'
export type Choice = Exclude<Mode, 'unset'>
export interface OfflineCatalog {
  terms: { term_id: string; name: string }[]
  term_id: string
  current_term_id: string
  manifest_id?: string
  config?: { class_id: string; term_name: string; calendar: string }
  items: { key: string; record_id: string; version: number; size: number; attachment_id?: string;
    status: 'ready' | 'pending' | 'missing' }[]
  done: number
  complete: boolean
  opened?: { key: string; body?: string; mime?: 'image/png' | 'image/jpeg'; data_b64?: string }
}
export const materialMessages: Record<string, string> = {
  missing: '园所资料缺件，请核对清单', changed: '清单已变更，请重新选择',
  unavailable: '暂时无法下载，请稍后重试', offline: '连接中断，已完成项目保留，联网后可续传',
  disk: '本机写入失败，请检查磁盘空间后重试', invalid: '资料校验失败，请联网重试',
  unresolved: '请先核对原操作回执',
}
export interface CopyInfo {
  materials_enabled?: boolean
  materials?: OfflineCatalog | null
  material_error?: string
  verify_due_at?: number
  verify_interval_ms?: number | null
  mode?: Mode
  revision?: number
  next_status?: string | null
  pending?: number
  body?: string
  draft?: string | null
  ready?: boolean
  offline?: boolean
  verified_at?: number
  received_at?: number | null
}
export const modeLabel = {
  unset: '尚未选择，不上传', local: '仅本机', manual: '待手动上传', auto: '待自动同步',
}

export function useRegistration(web: boolean) {
  const form = ref({
    account: '', display_name: '', password: '', site: 'S1', class_id: '',
    choices: [] as { class_id: string; name: string }[], owner: '', notice: '', busy: false,
  })
  const f = form.value
  let epoch = 0
  function clear() {
    epoch++
    f.account = f.password = f.display_name = f.owner = f.notice = f.class_id = ''
    f.choices = []
    f.busy = false
  }
  async function submit(action: 'register' | 'status' | 'class') {
    if (f.busy || !f.account || !f.password) return
    if (action === 'class' && (f.owner !== f.account ||
        !f.choices.some(c => c.class_id === f.class_id))) return
    const n = ++epoch
    const credentials = { account: f.account, password: f.password }
    const body = action === 'register' ? {
      ...credentials, site: f.site, kindergarten: f.site === 'S1' ? '甲园' : '乙园', display_name: f.display_name,
    } : action === 'class' ? { ...credentials, class_id: f.class_id } : credentials
    f.busy = true
    f.notice = f.password = f.owner = f.class_id = ''
    f.choices = []
    try {
      const result = web
        ? await gardenRequest(action === 'register' ? action : 'me/' + action, undefined, body)
        : await apiPost<Record<string, unknown>>('/api/protected-copy/identity/' + action, body)
      if (epoch !== n || credentials.account !== f.account) return
      const notices: Record<string, string> = {
        pending: '等待园方审核', rejected: '审核未通过，请联系园方',
        approved: '审核通过，请本人选班并再次输入密码', active: '已选班，请登录核对已有档案',
        disabled: '账号已停用，请联系园方',
      }
      if (typeof result.status !== 'string' || !Object.hasOwn(notices, result.status)) throw new Error()
      f.notice = notices[result.status]
      if (action === 'status' && result.status === 'approved' && Array.isArray(result.classes)) {
        f.choices = result.classes.filter(c => typeof c?.class_id === 'string' && typeof c.name === 'string')
        f.owner = f.account
      }
    } catch {
      if (epoch === n) f.notice = '操作未确认，请核对账号、密码和园方审核状态'
    } finally { if (epoch === n) f.busy = false }
  }
  return { form, clear, submit }
}
