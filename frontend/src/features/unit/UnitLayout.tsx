// 부대관리 페이지 공통 틀: breadcrumb + 제목 + 우측 버튼 → 요약 카드 → 본문, 그리고 모달.
import { useEffect } from 'react'
import type { FormEvent, ReactNode } from 'react'
import { PageHeading, SummaryCards } from './ScheduleBoard'
import type { SummaryCard } from './ScheduleBoard'

export function UnitPage({ title, action, cards, children }: { title: string; action?: ReactNode; cards?: SummaryCard[]; children: ReactNode }) {
  return <main className="unit-page">
    <PageHeading section="부대관리" title={title} action={action} />
    {cards && <SummaryCards cards={cards} />}
    {children}
  </main>
}

/** onSubmit이 있으면 본문을 form으로 감싸고 저장 버튼을 보여줍니다. */
export function UnitModal({ title, onClose, onSubmit, submitLabel = '저장', error, extraActions, children }: {
  title: string
  onClose: () => void
  onSubmit?: () => void
  submitLabel?: string
  error?: string
  extraActions?: ReactNode
  children: ReactNode
}) {
  useEffect(() => {
    const close = (event: KeyboardEvent) => { if (event.key === 'Escape') onClose() }
    window.addEventListener('keydown', close)
    return () => window.removeEventListener('keydown', close)
  }, [onClose])
  const submit = (event: FormEvent<HTMLFormElement>) => { event.preventDefault(); onSubmit?.() }

  return <div className="rm-create-person-backdrop" role="presentation" onMouseDown={event => { if (event.target === event.currentTarget) onClose() }}>
    <div className="rm-create-person-dialog unit-dialog" role="dialog" aria-modal="true" aria-label={title}>
      <header><div><span>부대관리</span><h2>{title}</h2></div><button type="button" aria-label="닫기" onClick={onClose}>×</button></header>
      <form onSubmit={submit}>
        {children}
        {error && <p className="rm-create-person-error" role="alert">{error}</p>}
        <footer>
          {extraActions}
          <button type="button" onClick={onClose}>{onSubmit ? '취소' : '닫기'}</button>
          {onSubmit && <button type="submit">{submitLabel}</button>}
        </footer>
      </form>
    </div>
  </div>
}
