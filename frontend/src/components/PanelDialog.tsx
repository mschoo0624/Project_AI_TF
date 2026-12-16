import { useEffect, useRef } from 'react'
import type { ReactNode } from 'react'

export default function PanelDialog({ title, onClose, children, drawer = false, alert = false, className = 'assignment-dialog' }: {
  title: string; onClose: () => void; children: ReactNode; drawer?: boolean; alert?: boolean; className?: string
}) {
  const ref = useRef<HTMLDialogElement>(null)
  useEffect(() => {
    const trigger = document.activeElement
    const dialog = ref.current
    dialog?.showModal()
    return () => {
      dialog?.close()
      if (trigger instanceof HTMLElement && trigger.isConnected) trigger.focus({ preventScroll: true })
    }
  }, [])
  return <dialog ref={ref} className={`${className}${drawer ? ' assignment-drawer' : ''}`}
    role={alert ? 'alertdialog' : 'dialog'} aria-label={title}
    onKeyDownCapture={event => {
      if (event.key === 'Escape') { event.preventDefault(); event.stopPropagation(); onClose() }
    }}
    onKeyDown={event => {
      event.stopPropagation()
      if (event.key !== 'Tab') return
      const buttons = [...event.currentTarget.querySelectorAll<HTMLElement>(
        'button:not(:disabled),a[href],input:not(:disabled),select:not(:disabled),textarea:not(:disabled),summary,[tabindex]:not([tabindex="-1"])',
      )].filter(element => element.getClientRects().length > 0)
      const first = buttons[0], last = buttons.at(-1)
      if (!first) { event.preventDefault(); event.currentTarget.focus(); return }
      if (!event.currentTarget.contains(document.activeElement)
        || (event.shiftKey ? document.activeElement === first : document.activeElement === last)) {
        event.preventDefault()
        const next = event.shiftKey ? last : first
        next?.focus()
      }
    }}
    onCancel={event => { event.preventDefault(); event.stopPropagation(); onClose() }}>
    {!drawer && <header><h2>{title}</h2><button type="button" aria-label="닫기" onClick={onClose}>×</button></header>}
    {children}
  </dialog>
}
