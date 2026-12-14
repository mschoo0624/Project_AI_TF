import { memo, useCallback, useEffect, useState } from 'react'
import './TravelManagementPage.css'
import { AttachmentCell } from './TravelAttachments'
import { ConfirmDialog, PersonHistory, RecordForm } from './TravelDialogs'
import {
  DATE_LABELS, KIND_LABELS, KIND_SHORT, daysBetween, draftFrom, dueText, emptyDraft, groupTasks, messageOf, travelPermissions, travelRequest,
} from './travelApi'
import type { Draft, Kind, Overview, Task, TravelRecord } from './travelApi'

// 365일 기준까지 이만큼 남으면 '임박'으로 셉니다.
const NEAR_LIMIT_DAYS = 30
const formatDate = (value: string | null) => value ? value.replaceAll('-', '.') : '—'

// 훈련 처리 단계 (서버의 treatment 값)
const TREATMENTS = ['해당 없음', '연기', '연기 · 재부과 필요', '보류 검토', '보류', '해소 대기', '보류 해소'] as const
const TREATMENT_TONE: Record<string, string> = {
  '연기': 'is-defer', '연기 · 재부과 필요': 'is-warning', '보류 검토': 'is-warning', '보류': 'is-hold',
  '해소 대기': 'is-warning', '보류 해소': 'is-returned',
}
const ABROAD = ['국외', '승선 중', '근무 중']
// 위치: 국외(승선·근무 중 포함) / 국내(하선·업무 종료 포함) / 예정
const locationTone = (record: TravelRecord) =>
  ABROAD.includes(record.location) ? 'is-abroad' : record.location === '예정' ? '' : 'is-returned'
const isHeld = (record: TravelRecord) => record.treatment === '보류' || record.treatment === '해소 대기'

function Period({ record, today }: { record: TravelRecord; today: string }) {
  if (record.kind === 'stay' && record.chain_days !== null) {
    return <>
      <strong className="rm-travel-days">{record.chain_days}일</strong>
      {record.chain_size > 1 && <small>{record.chain_size}건 합산</small>}
      {record.reach_date && !record.end_date && <small>{record.hold_days}일째 {formatDate(record.reach_date)}</small>}
    </>
  }
  if (record.kind === 'seaman' && record.reboard_deadline && record.is_latest) {
    const left = daysBetween(today, record.reboard_deadline)
    return <small>재승선 기한 {formatDate(record.reboard_deadline)} ({left >= 0 ? `D-${left}` : '지남'})</small>
  }
  return <small>{record.end_date ? '종료' : '진행 중'}</small>
}

type Permissions = ReturnType<typeof travelPermissions>

function TaskSection({ id, title, actionLabel, tasks, empty, note, today, permissions, onPerson, onConfirm, onRecord, onReboard }: {
  id: string; title: string; actionLabel?: string; tasks: Task[]; empty: string; note: string; today: string
  permissions: Permissions
  onPerson: (personId: string) => void; onConfirm: (task: Task) => void
  onRecord: (task: Task) => void; onReboard: (task: Task) => void
}) {
  const headingId = `trv-task-${id}`
  return <section className={`rm-travel-table-card trv-task-card trv-task-card--${id}`} aria-labelledby={headingId}>
    <div className="rm-travel-table-heading">
      <h2 id={headingId}>{title} <span className="trv-task-count">{tasks.length}명</span></h2>
      <span>{note}</span>
    </div>
    {!tasks.length ? <p className="trv-note trv-task-empty">{empty}</p> : <ul className="trv-tasks">
      {tasks.map(task => <li key={task.key} className={`is-${task.type}`}>
        <span className="trv-badge">{task.title}</span>
        <button type="button" className="trv-name" onClick={() => onPerson(task.person_id)}>
          <strong>{task.name}</strong><small>{KIND_SHORT[task.kind]}</small>
        </button>
        <div>
          <p>{task.reason}{task.trainings.length > 0 && ` (훈련 ${task.trainings.length}건)`}</p>
          <p className="trv-squad">{task.squad_label ? `현재 분대: ${task.squad_label}` : '현재 분대 없음'}</p>
          {task.blocked && <p className="trv-blocked">{task.blocked}</p>}
          {task.warning && <p className="trv-blocked">{task.warning}</p>}
        </div>
        <span className={`trv-due${task.due && task.due < today ? ' is-late' : ''}`}>
          {task.due ? `${task.due} (${dueText(today, task.due)})` : ''}
        </span>
        <div className="trv-task-action">
          {task.type === 'review'
            ? <button type="button" className="trv-button" onClick={() => onPerson(task.person_id)}>내용 확인</button>
            : task.type === 'reboard'
              ? permissions.edit && <button type="button" className="trv-button" onClick={() => onReboard(task)}>재승선 입력</button>
              : task.blocked
                ? permissions.edit && <button type="button" className="trv-button" onClick={() => onRecord(task)}>기록 수정</button>
                : permissions.confirm
                  ? <button type="button" className="trv-button is-primary" onClick={() => onConfirm(task)}>
                    {task.type === 'hold' || task.type === 'defer' ? actionLabel ?? task.action : task.action}</button>
                  : <small className="trv-note">승인권자 확정 필요</small>}
        </div>
      </li>)}
    </ul>}
  </section>
}

export default memo(function TravelManagementPage({ active = true, revision = 0, onDataChanged }: {
  active?: boolean
  revision?: number
  onDataChanged?: () => void
} = {}) {
  const [data, setData] = useState<Overview | null>(null)
  const [error, setError] = useState('')
  const [reload, setReload] = useState(0)
  const [query, setQuery] = useState('')
  const [statusFilter, setStatusFilter] = useState('전체')
  const [placeFilter, setPlaceFilter] = useState('전체')
  const [kindFilter, setKindFilter] = useState<Kind | ''>('')
  const [countryFilter, setCountryFilter] = useState('전체')
  const [form, setForm] = useState<Draft | null>(null)
  const [confirming, setConfirming] = useState<Task | null>(null)
  const [historyOf, setHistoryOf] = useState<string | null>(null)
  const permissions = travelPermissions()

  useEffect(() => {
    if (!active) return
    const controller = new AbortController()
    travelRequest<Overview>('/overview', 'GET', undefined, controller.signal)
      .then(result => { setData(result); setError('') })
      .catch(reason => { if (!controller.signal.aborted) setError(messageOf(reason)) })
    return () => controller.abort()
  }, [active, revision, reload])

  const refresh = useCallback(() => setReload(value => value + 1), [])
  const changed = useCallback(() => {
    refresh()
    // 보류·연기 명부와 인원 목록이 다시 불러오도록 알립니다.
    window.dispatchEvent(new Event('review-data-changed'))
    onDataChanged?.()
  }, [refresh, onDataChanged])

  if (!data) return <main className="rm-travel-page">
    {error
      ? <p className="rm-travel-error" role="alert">출입국 기록을 불러오지 못했습니다. {error} <button type="button" className="rm-travel-button" onClick={refresh}>다시 시도</button></p>
      : <p className="trv-note">불러오는 중…</p>}
  </main>

  // 표에는 이어서 계산하는 묶음마다 최신 기록 한 줄만 보여줍니다.
  const latest = data.records.filter(record => record.is_latest)
  const groups = groupTasks(data.tasks)
  const countries = ['전체', ...new Set(latest.map(record => record.country).filter(Boolean))]
  const rows = latest.filter(record =>
    (!query || `${record.name} ${record.person_id}`.toLowerCase().includes(query.trim().toLowerCase()))
    && (statusFilter === '전체' || record.treatment === statusFilter)
    && (placeFilter === '전체' || (placeFilter === '국외') === ABROAD.includes(record.location))
    && (!kindFilter || record.kind === kindFilter)
    && (countryFilter === '전체' || record.country === countryFilter))
  const countPeople = (match: (record: TravelRecord) => boolean) => new Set(latest.filter(match).map(r => r.person_id)).size
  const stats = [
    ['현재 해외 체류', countPeople(r => r.kind === 'stay' && r.location === '국외')],
    ['귀국 완료', countPeople(r => r.kind === 'stay' && r.location === '국내')],
    [`${latest[0]?.hold_days ?? data.rules.hold_days}일 기준 임박`, countPeople(r => r.kind === 'stay' && !r.end_date && r.treatment !== '보류'
      && !isHeld(r) && r.chain_days !== null && r.chain_days < r.hold_days && r.chain_days >= r.hold_days - NEAR_LIMIT_DAYS)],
    ['보류 적용', countPeople(isHeld)],
  ] as const

  const findRecord = (task: Task) => data.records.find(item => item.id === task.record_id)
  const openRecord = (task: Task) => {
    const record = findRecord(task)
    if (record) setForm(draftFrom(record))
  }
  const reboard = (task: Task) => {
    const record = findRecord(task)
    if (!record) return
    const next = draftFrom(record)
    setForm({ ...next, id: null, values: {
      ...next.values, start_date: data.today, end_date: null, expected_return_date: null, doc_confirmed: false, doc_memo: '',
    } })
  }

  const exportCsv = () => {
    const header = ['이름', '군번', '구분', '출국 국가', '출국·시작일', '귀국 예정일', '귀국·종료일', '국외 체류 일수(합산)', '위치', '훈련 처리', '자료 출처']
    const body = rows.map(r => [r.name, r.person_id, KIND_LABELS[r.kind], r.country, r.start_date, r.expected_return_date ?? '',
      r.end_date ?? '', r.chain_days ?? '', r.location, r.treatment, r.source])
    // 수식으로 해석되는 값은 앞에 작은따옴표를 붙입니다.
    const cell = (value: unknown) => `"${String(value).replace(/^[=+\-@]/, "'$&").replaceAll('"', '""')}"`
    const csv = [header, ...body].map(row => row.map(cell).join(',')).join('\n')
    const url = URL.createObjectURL(new Blob(['﻿' + csv], { type: 'text/csv;charset=utf-8;' }))
    const anchor = document.createElement('a')
    anchor.href = url
    anchor.download = '출국자-귀국자-현황.csv'
    anchor.click()
    URL.revokeObjectURL(url)
  }

  return <main className="rm-travel-page">
    <header className="rm-travel-header">
      <div>
        <p className="rm-travel-eyebrow">인원 현황 관리</p>
        <h1>출국자 / 귀국자</h1>
        <p className="rm-travel-description">해외 체류 현황을 확인하고, 처리할 일을 확정해 훈련 연기·보류에 반영합니다.</p>
      </div>
      <div className="rm-travel-actions">
        <button type="button" className="rm-travel-button rm-travel-button--secondary" onClick={exportCsv} disabled={!rows.length}>CSV 다운로드</button>
        {permissions.edit && <button type="button" className="rm-travel-button rm-travel-button--primary" onClick={() => setForm(emptyDraft())}>＋ 출입국 기록 등록</button>}
      </div>
    </header>
    {error && <p role="alert" className="rm-travel-error">{error}</p>}

    <section className="rm-travel-stats" aria-label="출입국 요약">
      {stats.map(([label, value]) => <article key={label}><span>{label}</span><strong>{value}<small>명</small></strong></article>)}
    </section>

    <div className="trv-task-pair">
      <TaskSection id="hold" title="처리할 일 1 · 보류 전환" actionLabel="보류 전환" tasks={groups.hold}
        empty="보류 전환할 사람이 없습니다." note="승인권자가 확정해야 훈련 연기·보류와 인원 상태에 반영됩니다"
        today={data.today} permissions={permissions} onPerson={setHistoryOf} onConfirm={setConfirming} onRecord={openRecord} onReboard={reboard} />
      <TaskSection id="defer" title="처리할 일 2 · 연기 전환" actionLabel="연기 전환" tasks={groups.defer}
        empty="연기 전환할 사람이 없습니다." note="승인권자가 확정해야 훈련 연기·보류와 인원 상태에 반영됩니다"
        today={data.today} permissions={permissions} onPerson={setHistoryOf} onConfirm={setConfirming} onRecord={openRecord} onReboard={reboard} />
    </div>
    {groups.other.length > 0 && <TaskSection id="other" title="그 밖의 처리할 일" tasks={groups.other}
      empty="" note="보류 해소·재검토·재승선·직접 확인"
      today={data.today} permissions={permissions} onPerson={setHistoryOf} onConfirm={setConfirming} onRecord={openRecord} onReboard={reboard} />}

    <section className="rm-travel-filter" aria-label="출입국 기록 검색">
      <label className="rm-travel-search">
        <span aria-hidden="true">⌕</span>
        <input value={query} onChange={event => setQuery(event.target.value)} placeholder="이름 또는 군번 검색" />
      </label>
      <select aria-label="위치 필터" value={placeFilter} onChange={event => setPlaceFilter(event.target.value)}>
        <option value="전체">전체 위치</option><option>국외</option><option>국내</option>
      </select>
      <select aria-label="훈련 처리 필터" value={statusFilter} onChange={event => setStatusFilter(event.target.value)}>
        <option value="전체">전체 훈련 처리</option>
        {TREATMENTS.map(value => <option key={value}>{value}</option>)}
      </select>
      <select aria-label="구분 필터" value={kindFilter} onChange={event => setKindFilter(event.target.value as Kind | '')}>
        <option value="">전체 구분</option>
        {(Object.keys(KIND_LABELS) as Kind[]).map(kind => <option key={kind} value={kind}>{KIND_LABELS[kind]}</option>)}
      </select>
      <select aria-label="국가 필터" value={countryFilter} onChange={event => setCountryFilter(event.target.value)}>
        {countries.map(country => <option key={country}>{country}</option>)}
      </select>
      <span className="rm-travel-result-count">총 {rows.length}건</span>
    </section>

    <section className="rm-travel-table-card">
      <div className="rm-travel-table-heading">
        <h2>출입국 기록</h2>
        <span>이름을 누르면 이력·정정·처리 취소를 할 수 있습니다 · {latest.length}건</span>
      </div>
      <div className="rm-travel-table-scroll">
        <table className="rm-travel-table">
          <thead><tr>
            <th>이름 / 군번</th><th>구분 / 국가</th><th>출국일</th><th>귀국 예정일</th>
            <th>실제 귀국일</th><th>해외 체류 기간</th><th>위치</th><th>훈련 처리</th><th>첨부파일</th>
          </tr></thead>
          <tbody>
            {rows.map(record => <tr key={record.id}>
              <td><button type="button" className="trv-name" onClick={() => setHistoryOf(record.person_id)}>
                <strong>{record.name}</strong><small>{record.person_id}</small></button></td>
              <td>{KIND_SHORT[record.kind]}{record.country && <small>{record.country}</small>}</td>
              <td>{record.kind !== 'stay' && <small>{DATE_LABELS[record.kind][0]}</small>}{formatDate(record.start_date)}</td>
              <td>{record.end_date ? '' : formatDate(record.expected_return_date)}</td>
              <td>{record.kind !== 'stay' && <small>{DATE_LABELS[record.kind][1]}</small>}
                {record.end_date ? formatDate(record.end_date) : permissions.edit
                  ? <button type="button" className="trv-button" onClick={() => setForm(draftFrom(record))}>
                    {DATE_LABELS[record.kind][1].replace('일', '')} 입력</button>
                  : '—'}</td>
              <td><Period record={record} today={data.today} /></td>
              <td><span className={`rm-travel-status ${locationTone(record)}`}>{record.location}</span></td>
              <td><span className={`rm-travel-status ${TREATMENT_TONE[record.treatment] ?? ''}`}>{record.treatment}</span></td>
              <td><AttachmentCell record={record} onChanged={refresh} /></td>
            </tr>)}
            {!rows.length && <tr><td colSpan={9} className="rm-travel-empty">{latest.length ? '검색 조건에 맞는 기록이 없습니다.' : '등록된 출입국 기록이 없습니다.'}</td></tr>}
          </tbody>
        </table>
      </div>
    </section>

    <aside className="rm-travel-guideline">
      <div><strong>적용 기준 안내</strong>
        <p>출국일과 귀국일 모두 해외 체류일수에 포함됩니다. 국내 체류가 {data.rules.merge_days}일 이내인 재출국은 합산하며(국내에 머문 날은 {data.rules.count_domestic ? '포함' : '제외'} — 담당 부서 확인 필요),
          {' '}{data.rules.hold_days}일 미만이면 겹치는 훈련을 연기, 이상이면 보류 전환을 안내합니다. 외항선원은 하선 후 {data.rules.reboard_days}일까지 재승선이 없으면 하선일 기준으로 해소하고,
          국제선 조종사·승무원은 업무 확인 후 보류합니다. 보류 범위는 올해 1·2차 훈련입니다. &lsquo;보류 검토&rsquo;·&lsquo;해소 대기&rsquo;는 위 처리할 일을 확정해야 바뀌고, &lsquo;연기 · 재부과 필요&rsquo;는 귀국 후 연기한 훈련을 다시 부과해야 하는 사람입니다.</p></div>
      <small>※ 예비군 교육훈련 훈령 제23·24조, 별표 7 기준의 보조 기능입니다. 확정 전에 현행 규정과 증빙을 확인하세요.</small>
    </aside>

    {historyOf && <PersonHistory personId={historyOf} revision={reload}
      notes={data.tasks.filter(task => task.person_id === historyOf && task.type === 'review')}
      onEdit={record => setForm(draftFrom(record))} onChanged={changed} onClose={() => setHistoryOf(null)} />}
    {form && <RecordForm initial={form} today={data.today} onClose={() => setForm(null)} onSaved={() => { setForm(null); changed() }} />}
    {confirming && <ConfirmDialog task={confirming} onClose={() => { setConfirming(null); refresh() }}
      onDone={() => { setConfirming(null); changed() }} />}
  </main>
})
