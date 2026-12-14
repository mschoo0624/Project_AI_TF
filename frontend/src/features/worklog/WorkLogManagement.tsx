import { useEffect, useMemo, useState } from 'react'
import { displayDate, displayTimestamp, errorText, workLogRequest, type WorkLogSummary, type WorkLogSnapshot } from './api'
import WorkLogDigitalEditor from './WorkLogDigitalEditor'
import WorkLogPdfView from './WorkLogPdfView'
import WorkLogPreview from './WorkLogPreview'
import useWorkLogEditor from './useWorkLogEditor'
import './WorkLogManagement.css'

export default function WorkLogManagement() {
  const state = useWorkLogEditor()
  const { selectedDate, detail, editor, current, busy } = state
  const [expanded, setExpanded] = useState<Record<string, boolean>>({})
  const [search, setSearch] = useState('')
  const [view, setView] = useState<'current' | 'saved'>('current')
  const [template, setTemplate] = useState(false)
  const [selectedRevision, setSelectedRevision] = useState<number | null>(null)
  const [snapshotResult, setSnapshotResult] = useState<{ key: string; value: WorkLogSnapshot | null; error: string }>({ key: '', value: null, error: '' })
  const revision = detail?.revisions.find(item => item.revision === selectedRevision)?.revision ?? detail?.revisions[0]?.revision ?? null
  const snapshotKey = view === 'saved' && detail && revision ? `${detail.date}/${revision}` : ''
  const snapshot = snapshotResult.key === snapshotKey ? snapshotResult.value : null
  const snapshotError = snapshotResult.key === snapshotKey ? snapshotResult.error : ''

  useEffect(() => {
    if (!snapshotKey) return
    const [day, number] = snapshotKey.split('/')
    const controller = new AbortController()
    workLogRequest<WorkLogSnapshot>(`/${day}/revisions/${number}`, { signal: controller.signal })
      .then(value => { if (!controller.signal.aborted) setSnapshotResult({ key: snapshotKey, value, error: '' }) })
      .catch(cause => { if (!controller.signal.aborted) setSnapshotResult({ key: snapshotKey, value: null, error: errorText(cause) }) })
    return () => controller.abort()
  }, [snapshotKey, state.refreshKey])

  const chooseDate = (date: string) => {
    if (date === selectedDate || state.selectDate(date)) {
      setView('current'); setTemplate(false); setSelectedRevision(null)
      setExpanded(previous => ({ ...previous, [date.slice(0, 4)]: true, [date.slice(0, 7)]: true }))
    }
  }
  const chooseView = (next: 'current' | 'saved') => { setView(next); setTemplate(false) }
  const years = useMemo(() => {
    const term = search.trim()
    const groups = new Map<string, Map<string, WorkLogSummary[]>>()
    // The index is already ordered by descending date.
    for (const item of state.index) {
      if (term && !`${item.date} ${displayDate(item.date)}`.includes(term)) continue
      const year = item.date.slice(0, 4)
      const month = item.date.slice(0, 7)
      const months = groups.get(year) ?? new Map<string, WorkLogSummary[]>()
      const days = months.get(month) ?? []
      days.push(item)
      months.set(month, days)
      groups.set(year, months)
    }
    return [...groups]
  }, [state.index, search])
  const isExpanded = (key: string) => expanded[key] ?? selectedDate.startsWith(key)
  const toggle = (key: string) => setExpanded(previous => ({ ...previous, [key]: !isExpanded(key) }))
  const displayedDigital = view === 'saved' ? snapshot?.digital : state.approved ? current?.digital : editor?.digital
  const readOnly = view === 'saved' || !state.canEdit
  const displayedNotes = view === 'saved' ? snapshot?.notes ?? '' : state.approved ? current?.notes ?? '' : editor?.notes ?? ''
  const capturedAt = view === 'saved' ? snapshot?.population_captured_at : state.approved ? current?.population_captured_at : detail?.population_captured_at
  const displayedApproved = view === 'saved' ? snapshot?.status === 'approved' : state.approved
  const approval = view === 'saved' ? snapshot : current
  const savedPdfRevision = view === 'saved' ? revision : state.approved ? current?.approved_revision
    : !state.dirty && !detail?.has_unconfirmed_changes ? detail?.revisions[0]?.revision : null

  return <section className="worklog">
    <header className="worklog-heading"><div><h1>일일 업무일지</h1><p>항목별 디지털 기록과 종이 양식 PDF를 함께 저장합니다.</p></div>
      <div className="worklog-heading-actions">
        <button type="button" className="worklog-btn" disabled={!state.today || Boolean(busy)} onClick={() => chooseDate(state.today)}>오늘 업무</button>
        <button type="button" className="worklog-btn" disabled={Boolean(busy)} onClick={state.reload}>새로고침</button>
        <button type="button" className="worklog-btn" onClick={() => setTemplate(value => !value)}>{template ? '업무일지 PDF' : '원본 양식'}</button>
      </div>
    </header>
    {state.loadingError && <div className="worklog-error" role="alert">{state.loadingError}</div>}
    {state.actionError && <div className="worklog-error" role="alert">{state.actionError}</div>}
    {state.limitError && <div className="worklog-error" role="alert">{state.limitError}</div>}
    {state.message && <div className="worklog-success" role="status">{state.message}</div>}
    {state.stale && <div className="worklog-warning" role="alert">서버에 새로운 업무 또는 변경된 일지가 있습니다. 작성 중인 내용은 유지했습니다. 새로고침하여 최신 내용을 확인하세요.</div>}
    <div className="worklog-layout">
      <aside className="worklog-explorer" aria-label="업무일지 탐색기">
        <div className="worklog-search"><input type="search" aria-label="업무일지 날짜 검색" placeholder="날짜 검색 (YYYY-MM-DD)" value={search} onChange={event => setSearch(event.target.value)} /></div>
        <nav className="worklog-tree" aria-label="연도 및 월">{years.map(([year, months]) => <div key={year}>
          <button type="button" className="worklog-tree-row worklog-tree-year" onClick={() => toggle(year)} aria-expanded={isExpanded(year)}><span>{year}년</span><span>{isExpanded(year) ? '▲' : '▼'}</span></button>
          {isExpanded(year) && [...months].map(([month, days]) => <div key={month} className="worklog-month-group">
            <button type="button" className="worklog-tree-row worklog-tree-month" onClick={() => toggle(month)} aria-expanded={isExpanded(month)}><span>{Number(month.slice(5))}월</span><span>{isExpanded(month) ? '▲' : '▼'}</span></button>
            {isExpanded(month) && <div className="worklog-month-entries">{days.map(item => <button type="button" key={item.date} disabled={Boolean(busy)}
              className={`worklog-tree-file ${selectedDate === item.date ? 'is-selected' : ''}`} aria-current={selectedDate === item.date ? 'page' : undefined} onClick={() => chooseDate(item.date)}>
              <span className="worklog-file-icon" aria-hidden="true" /><span><strong>{displayDate(item.date)}{item.date === state.today ? ' · 오늘' : ''}</strong>
                <small>{item.event_count}건 · {item.status === 'approved' ? '결재 완료' : item.has_unconfirmed_changes || !item.revision ? '작성 중' : '저장됨'}</small></span>
            </button>)}</div>}
          </div>)}
        </div>)}{!years.length && <p className="worklog-message">{search ? '검색 결과가 없습니다.' : '목록을 불러오는 중입니다…'}</p>}</nav>
        <p className="worklog-explorer-note">디지털 기록과 PDF는 날짜·저장 버전별로 보관합니다. 결재 후에는 수정할 수 없습니다.</p>
      </aside>
      <main className="worklog-content" aria-busy={Boolean(busy) || (!detail && !state.loadingError)}>
        <div className="worklog-content-head"><h2>{selectedDate ? `${displayDate(selectedDate)} 업무일지` : '업무일지'}</h2>
          {detail && <span className={`worklog-status ${displayedApproved ? 'is-approved' : ''}`}>{displayedApproved ? '결재 완료' : view === 'saved' ? '저장본' : '작성 중'}</span>}
        </div>
        <div className="worklog-document-toolbar"><div className="worklog-view-tabs" aria-label="업무일지 기록 선택">
          <button type="button" className={view === 'current' ? 'is-active' : ''} onClick={() => chooseView('current')}>현재 일지</button>
          <button type="button" className={view === 'saved' ? 'is-active' : ''} disabled={!detail?.revisions.length} onClick={() => chooseView('saved')}>저장 기록</button>
        </div>{view === 'saved' && <select aria-label="저장한 업무일지 버전" value={revision ?? ''} onChange={event => setSelectedRevision(Number(event.target.value))}>
          {detail?.revisions.map(item => <option key={item.revision} value={item.revision}>{item.revision}차 · {displayTimestamp(item.confirmed_at)}</option>)}
        </select>}</div>
        {displayedApproved && approval?.approved_at && <p className="worklog-saved-note">{displayTimestamp(approval.approved_at)} · {approval.approved_by} 결재 완료</p>}
        {view === 'saved' && snapshot && <p className="worklog-saved-note">{displayTimestamp(snapshot.confirmed_at)} · {snapshot.confirmed_by} 저장 · {snapshot.revision}차</p>}
        <div className="worklog-digital-scroll">
          {!detail ? <p className="worklog-message">{state.loadingError ? '업무일지를 불러오지 못했습니다. 새로고침해 주세요.' : '업무일지를 불러오는 중입니다…'}</p>
            : view === 'saved' && !snapshot ? <p className={snapshotError ? 'worklog-error' : 'worklog-message'} role={snapshotError ? 'alert' : 'status'}>{snapshotError || '저장한 디지털 기록을 불러오는 중입니다…'}</p>
              : !displayedDigital ? <p className="worklog-message">이 저장본은 디지털 기록 도입 전 자료입니다. 당시 PDF를 오른쪽에서 확인할 수 있습니다.</p>
                : <>
                  <p className="worklog-population-note">{capturedAt ? `자원 현황 수집: ${displayTimestamp(capturedAt)}` : '당시 자원 현황이 기록되지 않아 인원수를 자동으로 채우지 않았습니다.'}</p>
                  <WorkLogDigitalEditor digital={displayedDigital} readOnly={readOnly} disabled={Boolean(busy)} onChange={state.changeRow} onAdd={state.addRow} onRemove={state.removeRow} />
                </>}
          {(view === 'current' ? Boolean(editor) : Boolean(snapshot)) && <div className="worklog-notes"><label htmlFor="worklog-notes">비고</label>
            {readOnly ? <p>{displayedNotes || '기록된 비고가 없습니다.'}</p> : <textarea id="worklog-notes" maxLength={20000} rows={3} value={displayedNotes} disabled={Boolean(busy)}
              onChange={event => state.changeNotes(event.target.value)} placeholder="추가로 기록할 내용을 입력하세요." />}
          </div>}
        </div>
        {detail && view === 'current' && <div className="worklog-confirm">
          <p>{state.approved ? '이 날짜의 디지털 기록과 PDF가 확정되었습니다.' : state.dirty ? '저장하지 않은 변경사항이 있습니다.' : detail.has_unconfirmed_changes || !detail.revisions.length ? '내용을 확인하고 디지털 기록과 PDF를 저장하세요.' : '저장한 내용을 결재할 수 있습니다.'}</p>
          <div className="worklog-confirm-actions">
            <button type="button" className="worklog-btn" disabled={!state.canSave} onClick={() => void state.save()}>{busy === 'save' ? '저장 중…' : '저장'}</button>
            {current?.permissions.can_approve && !state.approved && <button type="button" className="worklog-btn worklog-btn--primary" disabled={!state.canApprove} onClick={() => void state.approve()}>{busy === 'approve' ? '결재 중…' : '결재 완료'}</button>}
          </div>
        </div>}
      </main>
      <aside className="worklog-preview-pane" aria-label="업무일지 PDF">
        <div className="worklog-content-head"><h2>{template ? '원본 양식' : savedPdfRevision ? `${savedPdfRevision}차 저장 PDF` : 'PDF 미리보기'}</h2></div>
        {template ? <WorkLogPdfView key="template" path="/template" filename="일일 업무일지 양식.pdf" />
          : !detail || !editor ? <p className="worklog-message">업무일지를 불러오는 중입니다…</p>
            : savedPdfRevision ? <WorkLogPdfView key={`${detail.date}-${savedPdfRevision}`} path={`/${detail.date}/revisions/${savedPdfRevision}/pdf`} filename={`${detail.date}_업무일지_${savedPdfRevision}차.pdf`} />
              : state.stale ? <p className="worklog-message">최신 업무일지를 확인한 뒤 PDF를 미리 볼 수 있습니다.</p>
                : <WorkLogPreview key={detail.date} date={detail.date} notes={editor.notes} digital={editor.digital} eventId={detail.last_event_id} version={detail.version} refreshKey={state.refreshKey} />}
      </aside>
    </div>
  </section>
}
