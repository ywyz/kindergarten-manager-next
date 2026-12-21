export function autoResizeTextarea(el: HTMLTextAreaElement | null): void {
  if (!el) return
  el.style.height = 'auto'
  const next = Math.min(Math.max(el.scrollHeight, 96), 420)
  el.style.height = `${next}px`
  el.style.overflowY = el.scrollHeight > 420 ? 'auto' : 'hidden'
}

export function focusWithoutScroll(el: HTMLElement | null): void {
  if (!el) return
  try {
    el.focus({ preventScroll: true })
  } catch {
    el.focus()
  }
}
