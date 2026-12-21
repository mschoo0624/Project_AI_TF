// Session-only descriptions for logout warnings. Draft data stays in its feature.
const pending = new Map<string, string>()
const warnBeforeUnload = (event: BeforeUnloadEvent) => { event.preventDefault(); event.returnValue = '' }
const updateUnloadWarning = () => {
  if (typeof window === 'undefined') return
  window.removeEventListener('beforeunload', warnBeforeUnload)
  if (pending.size) window.addEventListener('beforeunload', warnBeforeUnload)
}

export function setUnsavedWork(key: string, message: string | null): void {
  if (message) pending.set(key, message)
  else pending.delete(key)
  updateUnloadWarning()
}

export const getUnsavedWork = (): string[] => [...new Set(pending.values())]
export const clearUnsavedWork = (): void => { pending.clear(); updateUnloadWarning() }
