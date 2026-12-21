import { useEffect, useMemo, useState } from 'react'
import OperationalStatusBadges from '../resource/OperationalStatusBadges'
import {
  createReviewLoader, reviewClassification, reviewReason,
  type Bootstrap, type Person, type QueueItem,
} from './api'
import './ReviewManagement.css'
import { reconcileReviewDrafts } from './reviewDrafts'
import '../../components/PersonnelDetailTheme.css'
import PostponementModule from './PostponementModule'
import EvidenceReviewPanel from './EvidenceReviewPanel'
import DecisionResultPanel from './DecisionResultPanel'
import EvidencePdf from './EvidencePdf'
import useSubmissionDetail from './useSubmissionDetail'
import type { Proof } from './classifierApi'
import { formatApprovalTime } from './classifierApi'
import WorkspaceTabs from '../../components/WorkspaceTabs'
import { RosterHeading, RosterSummary, RosterPagination } from '../../components/PersonnelRosterParts'

// Shared live submission data is adapted in ./api.ts.
type ReviewTab = 'roster' | 'inbox' | 'ai'
type QueuedRow = QueueItem & { done: string | null }

function applicationDate(item: QueueItem): string {
  return item.application_date?.replace(/-/g, '.') || '—'
}

function ClassChip({ label }: { label: string }) {
  const tone = label.includes('연기') ? 'postponed' : label.includes('보류') || label.includes('후순위') ? 'deferred' : 'normal'
  return <span className={`review-class-chip ${tone}`}>{label}</span>
}

function Tabs({ tab, setTab }: { tab: ReviewTab; setTab: (tab: ReviewTab) => void }) {
  return <WorkspaceTabs<ReviewTab> label="보류·연기 페이지" value={tab} onChange={setTab}
    items={[{ id: 'roster', label: '보류/연기자 명부' }, { id: 'inbox', label: '검토함' }, { id: 'ai', label: '서류 AI 판정' }]} />
}

function ReasonList({ title, items, alert = false }: { title: string; items: string[]; alert?: boolean }) {
  if (!items.length) return null
  return <section className={`review-reasons ${alert ? 'alert' : ''}`}>
    <h3>{title}</h3>
    <ul>{items.map((reason, index) => <li key={index}>{alert ? '! ' : '· '}{reason}</li>)}</ul>
  </section>
}

function PersonDetail({ person, onClose }: { person: Person; onClose: () => void }) {
  return (
    <div className="review-modal-backdrop" onMouseDown={event => { if (event.target === event.currentTarget) onClose() }}>
      <section className="review-person-modal" role="dialog" aria-modal="true" aria-label={`${person.name} 상세 정보`}>
        <header className="review-person-modal-header">
          <div><p className="review-modal-eyebrow">RESERVIST</p><h2>{person.name}</h2>
            <p className="review-muted">{person.person_id} · {person.occupation ?? '—'} · {person.branch}</p></div>
          <button type="button" className="review-close" aria-label="상세창 닫기" onClick={onClose}>×</button>
        </header>
        <div className="review-person-modal-body">
          <div className="review-person-summary"><ClassChip label={person.classification} />
            <OperationalStatusBadges statuses={person.operational_statuses} />
            {person.rule_code && <span className="review-muted">{person.rule_code}</span>}
            <span className="review-muted">{person.resource_year}년차 · 동원지정 {person.mobilization_designated ? 'O' : 'X'}</span>
          </div>
          <div className="review-stat-grid">
            {[
              ['동원훈련', person.mobilization],
              ['교육훈련', person.training],
              ['부과 시간', person.hours == null ? '—' : `${person.hours}h${person.makeup_hours ? ` +보충${person.makeup_hours}` : ''}`],
              ['이월', person.carryover == null ? '—' : `${person.carryover}h`],
            ].map(([label, value]) => <div className="review-stat" key={label}><small>{label}</small><strong>{value}</strong></div>)}
          </div>
          <ReasonList title="판정 근거" items={person.reasons} />
          <ReasonList title="알람" items={person.alerts} alert />
          {person.travel && <ReasonList title="출입국 직권 처리" items={person.travel.map(item => {
            const targets = item.trainings.filter(t => t.applied).map(t => `${t.training_type} ${t.round ?? ''}차 ${t.date ?? ''}`)
            return `${item.type === 'hold' ? '보류' : '연기'} (${item.kind_label}) ${item.start_date} ~ ${item.end_date ?? '진행 중'} · 적용 훈련: ${targets.join(', ') || '아직 없음'} · 처리: ${item.decided_by}`
          })} />}
          {person.documents.length > 0 && <section className="review-person-documents"><h3>제출 서류</h3>
            <div className="review-document-list">{person.documents.map(doc => <div className="review-document-row" key={doc.id}>
              <div><strong>{doc.type === '—' ? doc.filename : doc.type}</strong><span className="review-muted">{doc.owner}</span>{doc.file_path && <a className="review-document-download" href={`${doc.file_path}?download=true`} download={doc.filename} aria-label={`${doc.filename} 다운로드`}>서류 다운로드</a>}</div>
              <div><span className="review-muted">신청 접수일 {doc.application_date || '—'}</span><span className="review-muted">발급일 {doc.issued}</span><span className="review-document-status">{doc.status}</span>{doc.status === '승인' && <span className="review-muted">승인 일시: {formatApprovalTime(doc.reviewed_at)} (한국시간)</span>}</div>
            </div>)}</div>
          </section>}
        </div>
      </section>
    </div>
  )
}

function RosterView({ people, onSelect }: { people: Person[]; onSelect: (person: Person) => void }) {
  const [input, setInput] = useState('')
  const [search, setSearch] = useState('')
  const [classification, setClassification] = useState('')
  const [onlyPending, setOnlyPending] = useState(false)
  const [page, setPage] = useState(1)
  const filtered = useMemo(() => people.filter(person => {
    const term = search.trim().toLowerCase()
    if (term && !person.name.toLowerCase().includes(term) && !person.person_id.toLowerCase().includes(term)) return false
    if (classification && person.classification !== classification) return false
    if (onlyPending && person.pending_count === 0) return false
    return true
  }), [people, search, classification, onlyPending])
  const pages = Math.max(1, Math.ceil(filtered.length / 20))
  const currentPage = Math.min(page, pages)
  const shown = filtered.slice((currentPage - 1) * 20, currentPage * 20)

  return <section className="rm-roster-layout rm-managed-roster">
    <div className="rm-roster-main">
      <RosterHeading>보류·연기 대상자 관리</RosterHeading>
      <RosterSummary metrics={[
        { label: '전체 대상자', value: `${people.length.toLocaleString('ko-KR')}명`, description: '신청·출입국 직권 인원', color: 'blue' },
        { label: '보류자', value: `${people.filter(p => p.classification.includes('보류')).length.toLocaleString('ko-KR')}명`, description: '보류 승인 인원', color: 'blue' },
        { label: '연기자', value: `${people.filter(p => p.classification === '연기').length.toLocaleString('ko-KR')}명`, description: '연기 승인 인원', color: 'green' },
        { label: '검토 필요', value: `${people.filter(p => p.pending_count > 0).length.toLocaleString('ko-KR')}명`, description: '검토 대기 신청 인원', color: 'orange' },
      ]} />
      <form className="rm-search-controls" onSubmit={event => { event.preventDefault(); setSearch(input); setPage(1) }}>
        <label className="rm-query-input"><span aria-hidden="true">⌕</span><input type="search" value={input}
          onChange={event => setInput(event.target.value)} placeholder="이름, 군번을 입력하세요." aria-label="성명 또는 군번 검색" /></label>
        <select value={classification} onChange={event => { setClassification(event.target.value); setPage(1) }} aria-label="분류">
          <option value="">전체 분류</option>
          {['법규보류', '방침보류', '보류', '연기', '해당없음'].map(value => <option key={value}>{value}</option>)}
        </select>
        <label className="rm-roster-filter-check"><input type="checkbox" checked={onlyPending} onChange={event => { setOnlyPending(event.target.checked); setPage(1) }} /> 검토 대기만</label>
        <button type="submit" className="rm-btn rm-btn-primary">검색</button>
        <button type="button" className="rm-btn" onClick={() => { setInput(''); setSearch(''); setClassification(''); setOnlyPending(false); setPage(1) }}>초기화</button>
      </form>
      <section className="rm-person-list" aria-label="보류·연기 대상자 목록">
        <div className="rm-person-list-toolbar"><span>대상자를 선택하면 신청·처리 정보를 확인할 수 있습니다.</span><span className="rm-list-total">총 {filtered.length.toLocaleString('ko-KR')}명</span></div>
        <div className="rm-list-scroll"><table className="rm-person-table rm-managed-table">
          <colgroup>{[16, 12, 16, 8, 12, 18, 8, 10].map((width, index) => <col key={index} style={{ width: `${width}%` }} />)}</colgroup>
          <thead><tr>{['군번', '성명', '직업', '연차', '상태 / 검토 분류', '훈련', '시간', '검토'].map(label => <th key={label} scope="col">{label}</th>)}</tr></thead>
          <tbody>{shown.map(person => <tr key={person.person_id} tabIndex={0}
            onClick={() => onSelect(person)} onKeyDown={event => { if (event.key === 'Enter' || event.key === ' ') { event.preventDefault(); onSelect(person) } }}>
            <td title={person.person_id}>{person.person_id}</td><td className="rm-table-name" title={person.name}>{person.name}</td><td title={person.occupation ?? undefined}>{person.occupation ?? '—'}</td>
            <td>{person.resource_year == null ? '—' : `${person.resource_year}년차`}</td><td>
              <OperationalStatusBadges statuses={person.operational_statuses} /><small>검토 분류: {person.classification}</small>
            </td>
            <td title={person.training}>{person.training}</td><td>{person.total_hours == null ? '—' : `${person.total_hours}h`}</td>
            <td>{person.pending_count > 0 ? `대기 ${person.pending_count}` : '—'}</td>
          </tr>)}</tbody>
        </table>{!filtered.length && <p className="rm-list-message">검색 결과가 없습니다.</p>}</div>
        <RosterPagination total={filtered.length} page={currentPage} pageSize={20} onPageChange={setPage} label="보류·연기 대상자 목록 페이지" />
      </section>
    </div>
  </section>
}

function InboxView({ queue, completed, onOpenAnalysis, active = true }: { queue: QueueItem[]; completed: QueueItem[]; onOpenAnalysis: (id: string) => void; active?: boolean }) {
  const [view, setView] = useState<'pending' | 'completed'>('pending')
  const source = view === 'pending' ? queue : completed
  const listTitle = view === 'pending' ? '검토 대상자 목록' : '처리 완료 문서'
  const [done, setDone] = useState<Record<string, string>>({})
  const items = useMemo<QueuedRow[]>(() => source.map(item => ({ ...item, done: done[item.id] ?? null })), [source, done])
  const [requestedId, setSelectedId] = useState<string | null>(queue[0]?.id ?? null)
  const selectedId = source.some(item => item.id === requestedId && !done[item.id]) ? requestedId : source.find(item => !done[item.id])?.id ?? null
  const [search, setSearch] = useState('')
  const [checkedIds, setCheckedIds] = useState<string[]>([])
  const [page, setPage] = useState(1)
  const [showReview, setShowReview] = useState(false)
  const [highlights, setHighlights] = useState<Proof[]>([])
  const pageSize = 20
  const selected = items.find(item => item.id === selectedId) ?? null
  const [detailRevision, setDetailRevision] = useState(0)
  const detail = useSubmissionDetail(selected?.submission, detailRevision, active)
  const filtered = useMemo(() => {
    const term = search.trim().toLowerCase()
    return term ? items.filter(item => item.person_name.toLowerCase().includes(term) || item.person_id.toLowerCase().includes(term)) : items
  }, [items, search])
  const pageCount = Math.max(1, Math.ceil(filtered.length / pageSize))
  const currentPage = Math.min(page, pageCount)
  const pageRows = filtered.slice((currentPage - 1) * pageSize, currentPage * pageSize)
  const allChecked = pageRows.length > 0 && pageRows.every(item => checkedIds.includes(item.id))
  const left = items.filter(item => !item.done).length
  const onDone = (label: string, changed: boolean, message?: string) => {
    if (!selectedId || !changed) return
    setDone(current => ({ ...current, [selectedId]: label }))
    const next = items.find(item => item.id !== selectedId && !item.done)
    setSelectedId(next?.id ?? null)
    void message
  }
  const chooseRow = (id: string) => { setSelectedId(id); setShowReview(true); setHighlights([]) }
  const changeView = (next: 'pending' | 'completed') => {
    if (next === view) return
    const rows = next === 'pending' ? queue : completed
    setView(next); setDone({})
    setSelectedId(rows[0]?.id ?? null); setCheckedIds([]); setPage(1); setHighlights([])
  }

  return <div className="review-inbox-grid">
    <section className="review-list-panel" aria-label={listTitle}>
      <header className="review-list-title">
        <svg viewBox="0 0 24 24" aria-hidden="true" fill="none" stroke="currentColor" strokeWidth="2.2" strokeLinecap="round" strokeLinejoin="round"><rect x="2.5" y="3" width="19" height="18" rx="1.5"/><path d="M3 16h5l2 3h4l2-3h5"/></svg>
        <div className="review-inbox-tabs" role="tablist" aria-label="문서 처리 상태">
          <button type="button" role="tab" aria-selected={view === 'pending'} onClick={() => changeView('pending')}>검토 대상자 목록</button>
          <button type="button" role="tab" aria-selected={view === 'completed'} onClick={() => changeView('completed')}>처리 완료 문서</button>
        </div>
      </header>
      <label className="review-search-box">
        <svg viewBox="0 0 24 24" aria-hidden="true" fill="none" stroke="currentColor" strokeWidth="1.9" strokeLinecap="round"><circle cx="10.8" cy="10.8" r="6.2"/><path d="m15.7 15.7 4.5 4.5"/></svg>
        <input type="search" value={search} onChange={event => { setSearch(event.target.value); setPage(1) }} placeholder="이름,군번을 입력하세요." aria-label="이름, 군번 검색" />
        <svg viewBox="0 0 24 24" aria-hidden="true" fill="none" stroke="currentColor" strokeWidth="1.9" strokeLinecap="round"><circle cx="10.8" cy="10.8" r="6.2"/><path d="m15.7 15.7 4.5 4.5"/></svg>
      </label>
      <div className="review-list-scroll"><table className="review-list-table">
        <colgroup><col className="review-col-check"/><col className="review-col-number"/><col className="review-col-name"/><col className="review-col-classification"/><col className="review-col-reason"/><col className="review-col-date"/></colgroup>
        <thead><tr>
          <th><input type="checkbox" checked={allChecked} aria-label="현재 페이지 전체 선택" onChange={event => setCheckedIds(prev => event.target.checked ? [...new Set([...prev, ...pageRows.map(item => item.id)])] : prev.filter(id => !pageRows.some(item => item.id === id)))} /></th>
          <th>No.</th><th>이름</th><th>분류</th><th>검토 사유</th><th>신청 접수일</th>
        </tr></thead>
        <tbody>{pageRows.map((item, index) => <tr key={item.id} className={`${selectedId === item.id ? 'selected' : ''} ${item.done ? 'done' : ''}`}
          onClick={() => chooseRow(item.id)} onKeyDown={event => { if (event.key === 'Enter') chooseRow(item.id) }} tabIndex={0} aria-selected={selectedId === item.id}>
          <td><input type="checkbox" checked={checkedIds.includes(item.id)} aria-label={`${item.person_name} 체크`} onClick={event => event.stopPropagation()} onChange={event => setCheckedIds(prev => event.target.checked ? [...new Set([...prev, item.id])] : prev.filter(id => id !== item.id))} /></td>
          <td>{(currentPage - 1) * pageSize + index + 1}</td>
          <td title={`${item.person_name} · ${item.person_id}`}>{item.person_name}</td>
          <td>{reviewClassification(item)}</td>
          <td title={reviewReason(item)}>{reviewReason(item)}</td>
          <td title={applicationDate(item)}>{applicationDate(item)}</td>
        </tr>)}</tbody>
      </table>{!pageRows.length && <p className="review-empty-state">{items.length ? '검색 결과가 없습니다.' : view === 'pending' ? '검토 대기 중인 서류가 없습니다.' : '처리 완료된 서류가 없습니다.'}</p>}</div>
      <footer className="review-list-footer"><span>전체 {filtered.length}명{checkedIds.length ? ` · 선택 ${checkedIds.length}명` : ''}</span>
        <nav aria-label="검토 목록 페이지"><button type="button" aria-label="이전 페이지" disabled={currentPage === 1} onClick={() => setPage(current => current - 1)}>‹</button>
          <span className="review-page-number">{currentPage}</span>
          <button type="button" aria-label="다음 페이지" disabled={currentPage === pageCount} onClick={() => setPage(current => current + 1)}>›</button></nav>
      </footer>
    </section>
    <section className="review-pdf-panel" aria-label="제출 서류 미리보기">
      <div className="review-pdf-cap" />
      {selected?.file_path && detail.item ? <EvidencePdf key={selected.id} item={detail.item} highlights={highlights} /> : detail.loading ? <p className="review-empty-state">문서를 불러오는 중…</p> : detail.error ? <p role="alert" className="review-empty-state">{detail.error}<button type="button" onClick={() => setDetailRevision(value => value + 1)}>다시 불러오기</button></p> :
        <div className="review-pdf-empty">{selected ? '이 서류에는 PDF 경로가 등록되어 있지 않습니다.' : '왼쪽에서 서류를 선택하세요.'}</div>}
    </section>
    <aside className="review-confirm-panel" aria-label={view === 'pending' ? '검토 대상자 확인' : '검토결과'}>
      <button type="button" className="review-confirm-title" aria-expanded={showReview} onClick={() => { setShowReview(current => !current); setHighlights([]) }}>
        <svg viewBox="0 0 24 24" aria-hidden="true" fill="none" stroke="currentColor" strokeWidth="1.8" strokeLinejoin="round"><path d="M6 2.5h8l5 5V21H6z"/><path d="M14 2.5V8h5M9 14l2 2 4-5"/></svg>
        <span>{view === 'pending' ? '검토대상자확인' : '검토결과'}</span><small>{showReview ? '접기 ▲' : '펼치기 ▼'}</small>
      </button>
      <div hidden={!showReview}>{selected ? detail.item ? view === 'completed' ?
        <DecisionResultPanel key={selected.id} submission={detail.item} active={active} loading={detail.loading} error={detail.error} onRefresh={() => setDetailRevision(value => value + 1)} onHighlight={setHighlights} onOpenAnalysis={onOpenAnalysis} /> :
        <EvidenceReviewPanel key={selected.id} submission={detail.item} active={active} onHighlight={setHighlights} onDone={onDone} onOpenAnalysis={onOpenAnalysis} /> :
        <p className="review-empty-state">{detail.error || '검토 정보를 불러오는 중…'}</p> :
        <p className="review-empty-state">서류를 선택하세요.</p>}</div>
    </aside>
    <span className="review-visually-hidden" aria-live="polite">{listTitle} {view === 'pending' ? left : items.length}건</span>
  </div>
}

export default function ReviewManagement({ active = true }: { active?: boolean }) {
  const [data, setData] = useState<Bootstrap | null>(null)
  const [error, setError] = useState('')
  const [tab, setTab] = useState<ReviewTab>('inbox')
  const [selectedPerson, setSelectedPerson] = useState<Person | null>(null)
  const [revision, setRevision] = useState(0)
  const [analysisId, setAnalysisId] = useState<string | null>(null)

  const reviewing = active && tab !== 'ai'
  useEffect(() => {
    if (!reviewing) return
    const controller = new AbortController()
    const load = createReviewLoader()
    let running = false
    let changedWhileLoading = false
    let refreshRosterPending = false
    const reload = async (refreshRoster = false) => {
      if (running) { changedWhileLoading = true; refreshRosterPending ||= refreshRoster; return }
      running = true
      try {
        const payload = await load(controller.signal, refreshRoster)
        if (!controller.signal.aborted) {
          reconcileReviewDrafts([...payload.queue, ...payload.completed].map(row => row.submission))
          setData(payload); setError('')
        }
      } catch (cause) {
        if (!controller.signal.aborted) setError(cause instanceof Error ? cause.message : '불러오지 못했습니다')
      } finally {
        running = false
        if (changedWhileLoading && !controller.signal.aborted) {
          changedWhileLoading = false
          const refresh = refreshRosterPending
          refreshRosterPending = false
          void reload(refresh)
        }
      }
    }
    void reload()
    const timer = window.setInterval(() => { if (!running) void reload() }, 5000)
    const refresh = () => { void reload(true) }
    window.addEventListener('review-data-changed', refresh)
    window.addEventListener('focus', refresh)
    return () => {
      controller.abort(); window.clearInterval(timer)
      window.removeEventListener('review-data-changed', refresh)
      window.removeEventListener('focus', refresh)
    }
  }, [reviewing, tab, revision])

  return <div className="review-management">
    <Tabs tab={tab} setTab={setTab} />
    <main className={`review-main-content${tab === 'roster' ? ' review-roster-content' : ''}`}>
      {tab === 'ai' && <PostponementModule active={active} initialSelectedId={analysisId} />}
      {tab !== 'ai' && (error ? <div role="alert" className="review-load-error"><strong>데이터를 불러오지 못했습니다</strong><p>{error}</p><button type="button" onClick={() => setRevision(value => value + 1)}>다시 불러오기</button></div> : !data ? <div className="review-loading">불러오는 중…</div> : tab === 'roster' ? <RosterView people={data.people} onSelect={setSelectedPerson} /> : null)}
      {data && <div className="review-inbox-pane" hidden={tab !== 'inbox' || !!error}>
        <InboxView active={active && tab === 'inbox' && !error} queue={data.queue} completed={data.completed} onOpenAnalysis={id => { setAnalysisId(id); setTab('ai') }} />
      </div>}
    </main>
    {selectedPerson && <PersonDetail person={selectedPerson} onClose={() => setSelectedPerson(null)} />}
  </div>
}
