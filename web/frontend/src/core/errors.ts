export function extractErrorMessage(body: unknown, fallback: string): string {
  if (typeof body === 'string' && body.trim() !== '') return body.trim()
  if (body && typeof body === 'object') {
    const detail = (body as { detail?: unknown }).detail
    if (typeof detail === 'string' && detail.trim() !== '') return detail.trim()
    if (Array.isArray(detail)) {
      const parts: string[] = []
      for (const item of detail) {
        if (typeof item === 'string' && item.trim() !== '') {
          parts.push(item.trim())
        } else if (item && typeof item === 'object') {
          const msg = (item as { msg?: unknown }).msg
          const loc = (item as { loc?: unknown }).loc
          if (typeof msg === 'string' && msg.trim() !== '') {
            const where = Array.isArray(loc)
              ? loc.filter((p) => typeof p === 'string' || typeof p === 'number').join('.')
              : ''
            parts.push(where ? `${where}：${msg.trim()}` : msg.trim())
          }
        }
      }
      if (parts.length > 0) return parts.join('；')
    }
  }
  return fallback
}

export function defaultHttpMessage(status: number): string {
  if (status === 401) return '会话已过期，请重新登录。'
  if (status === 403) return '没有权限执行此操作。'
  if (status === 404) return '未找到对应的记录。'
  if (status === 409) return '数据已被更新或请求冲突，请核对后再试。'
  if (status === 422) return '提交的内容不符合要求，请检查后重试。'
  if (status === 400) return '请求内容有误。'
  if (status >= 500) return '服务暂时不可用，操作结果未知。'
  return `请求未成功（${status}）。`
}
