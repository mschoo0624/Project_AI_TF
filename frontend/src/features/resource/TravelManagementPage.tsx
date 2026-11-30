import { memo, useMemo, useState } from 'react'
import type { FormEvent } from 'react'
import './TravelManagementPage.css'

type TravelStatus = '출국자' | '보류자' | '귀국자'

type TravelRecord = {
  id: number
  name: string
  serviceNumber: string
  country: string
  departureDate: string
  expectedReturnDate: string
  actualReturnDate: string
  status: TravelStatus
}

const initialRecords: TravelRecord[] = [
  { id: 1, name: '김민준', serviceNumber: '24-1024', country: '미국', departureDate: '2026-03-12', expectedReturnDate: '2026-12-20', actualReturnDate: '', status: '출국자' },
  { id: 2, name: '이서준', serviceNumber: '23-0815', country: '일본', departureDate: '2025-11-02', expectedReturnDate: '2026-11-15', actualReturnDate: '2026-11-14', status: '귀국자' },
  { id: 3, name: '박지훈', serviceNumber: '24-0318', country: '독일', departureDate: '2026-01-10', expectedReturnDate: '2027-01-05', actualReturnDate: '', status: '출국자' },
  { id: 4, name: '최도윤', serviceNumber: '22-1142', country: '캐나다', departureDate: '2025-10-01', expectedReturnDate: '2026-10-10', actualReturnDate: '2026-10-08', status: '귀국자' },
  { id: 5, name: '정하준', serviceNumber: '24-0671', country: '호주', departureDate: '2026-06-18', expectedReturnDate: '2026-12-30', actualReturnDate: '', status: '출국자' },
  { id: 6, name: '윤서연', serviceNumber: '23-0922', country: '영국', departureDate: '2025-12-01', expectedReturnDate: '2026-12-05', actualReturnDate: '', status: '보류자' },
]

const today = '2026-11-30'
const dateDiffInclusive = (start: string, end: string) => {
  if (!start || !end) return 0
  const from = new Date(`${start}T00:00:00`).getTime()
  const to = new Date(`${end}T00:00:00`).getTime()
  return Math.max(0, Math.floor((to - from) / 86400000) + 1)
}
const formatDate = (value: string) => value ? value.replaceAll('-', '.') : '—'

export default memo(function TravelManagementPage() {
  const [records, setRecords] = useState(initialRecords)
  const [query, setQuery] = useState('')
  const [statusFilter, setStatusFilter] = useState('전체')
  const [countryFilter, setCountryFilter] = useState('전체')
  const [showForm, setShowForm] = useState(false)
  const [draft, setDraft] = useState({
    name: '', serviceNumber: '', country: '미국', departureDate: today,
    expectedReturnDate: '', actualReturnDate: '',
  })

  const updateStatus = (id: number, status: TravelStatus) => {
    setRecords(current => current.map(record => record.id === id ? { ...record, status } : record))
  }
  const { rows, countries, overseasCount, returnedCount, nearLimitCount, holdCount } = useMemo(() => {
    const countries = new Set<string>()
    let overseasCount = 0
    let returnedCount = 0
    let nearLimitCount = 0
    let holdCount = 0
    const rows = records.map(record => {
      const days = dateDiffInclusive(record.departureDate, record.actualReturnDate || today)
      countries.add(record.country)
      if (record.status === '출국자') overseasCount += 1
      if (record.status === '귀국자') returnedCount += 1
      if (record.status === '보류자') holdCount += 1
      if (!record.actualReturnDate && days >= 335 && days < 365) nearLimitCount += 1
      return {
        ...record, days,
        hasReturned: Boolean(record.actualReturnDate) || record.status === '귀국자',
        searchText: `${record.name} ${record.serviceNumber}`.toLowerCase(),
      }
    })
    rows.sort((a, b) => Number(a.hasReturned) - Number(b.hasReturned)
      || b.departureDate.localeCompare(a.departureDate))
    return { rows, countries: ['전체', ...countries], overseasCount, returnedCount, nearLimitCount, holdCount }
  }, [records])
  const filteredRecords = useMemo(() => {
    const search = query.toLowerCase()
    return rows.filter(record =>
      record.searchText.includes(search)
      && (statusFilter === '전체' || record.status === statusFilter)
      && (countryFilter === '전체' || record.country === countryFilter),
    )
  }, [rows, query, statusFilter, countryFilter])

  const exportCsv = () => {
    const header = ['이름', '군번', '출국 국가', '출국일', '귀국 예정일', '실제 귀국일', '해외 체류 일수', '관리 상태']
    const rows = filteredRecords.map(record => [
      record.name, record.serviceNumber, record.country, record.departureDate,
      record.expectedReturnDate, record.actualReturnDate, record.days, record.status,
    ])
    const csv = [header, ...rows].map(row => row.map(value => `"${String(value).replaceAll('"', '""')}"`).join(',')).join('\n')
    const blob = new Blob(['\uFEFF' + csv], { type: 'text/csv;charset=utf-8;' })
    const url = URL.createObjectURL(blob)
    const anchor = document.createElement('a')
    anchor.href = url
    anchor.download = '출국자-귀국자-현황.csv'
    anchor.click()
    URL.revokeObjectURL(url)
  }

  const submitRecord = (event: FormEvent<HTMLFormElement>) => {
    event.preventDefault()
    setRecords(current => [{ ...draft, id: Math.max(0, ...current.map(record => record.id)) + 1, status: draft.actualReturnDate ? '귀국자' : '출국자' }, ...current])
    setShowForm(false)
    setDraft({ name: '', serviceNumber: '', country: '미국', departureDate: today, expectedReturnDate: '', actualReturnDate: '' })
  }

  return <main className="rm-travel-page">
    <header className="rm-travel-header">
      <div>
        <p className="rm-travel-eyebrow">인원 현황 관리</p>
        <h1>출국자 / 귀국자</h1>
        <p className="rm-travel-description">해외 체류 현황과 365일 기준 훈련 처리 상태를 확인합니다.</p>
      </div>
      <div className="rm-travel-actions">
        <button type="button" className="rm-travel-button rm-travel-button--secondary" onClick={exportCsv}>CSV 다운로드</button>
        <button type="button" className="rm-travel-button rm-travel-button--primary" onClick={() => setShowForm(true)}>＋ 출입국 기록 등록</button>
      </div>
    </header>

    <section className="rm-travel-stats" aria-label="출입국 요약">
      <article><span>현재 해외 체류</span><strong>{overseasCount}<small>명</small></strong></article>
      <article><span>귀국 완료</span><strong>{returnedCount}<small>명</small></strong></article>
      <article><span>365일 기준 임박</span><strong>{nearLimitCount}<small>명</small></strong></article>
      <article><span>보류자 전환 대상</span><strong>{holdCount}<small>명</small></strong></article>
    </section>

    <section className="rm-travel-filter" aria-label="출입국 기록 검색">
      <label className="rm-travel-search">
        <span aria-hidden="true">⌕</span>
        <input value={query} onChange={event => setQuery(event.target.value)} placeholder="이름 또는 군번 검색" />
      </label>
      <select aria-label="상태 필터" value={statusFilter} onChange={event => setStatusFilter(event.target.value)}>
        <option>전체</option><option>출국자</option><option>보류자</option><option>귀국자</option>
      </select>
      <select aria-label="국가 필터" value={countryFilter} onChange={event => setCountryFilter(event.target.value)}>
        {countries.map(country => <option key={country}>{country}</option>)}
      </select>
      <span className="rm-travel-result-count">총 {filteredRecords.length}건</span>
    </section>

    <section className="rm-travel-table-card">
      <div className="rm-travel-table-heading">
        <h2>출입국 기록</h2>
        <span>상태는 표에서 바로 변경할 수 있습니다 · {records.length}건</span>
      </div>
      <div className="rm-travel-table-scroll">
        <table className="rm-travel-table">
          <thead><tr>
            <th>이름 / 군번</th><th>출국 국가</th><th>출국일</th><th>귀국 예정일</th>
            <th>실제 귀국일</th><th>해외 체류 기간</th><th>훈련 처리</th><th>관리 상태</th>
          </tr></thead>
          <tbody>
            {filteredRecords.map(record => {
              const { days, status } = record
              return <tr key={record.id}>
                <td><strong>{record.name}</strong><small>{record.serviceNumber}</small></td>
                <td>{record.country}</td>
                <td>{formatDate(record.departureDate)}</td>
                <td>{record.hasReturned ? '' : formatDate(record.expectedReturnDate)}</td>
                <td>{formatDate(record.actualReturnDate)}</td>
                <td><strong className="rm-travel-days">{days}일</strong></td>
                <td>{status === '귀국자' ? '귀국 처리' : status === '보류자' ? '훈련 보류' : '훈련 연기'}</td>
                <td>
                  <label className={`rm-travel-status-control ${status === '귀국자' ? 'is-returned' : status === '보류자' ? 'is-hold' : 'is-abroad'}`}>
                    <span className="sr-only">{record.name} 상태 변경</span>
                    <select aria-label={`${record.name} 관리 상태 변경`} value={status} onChange={event => updateStatus(record.id, event.target.value as TravelStatus)}>
                      <option value="출국자">출국자</option><option value="보류자">보류자</option><option value="귀국자">귀국자</option>
                    </select>
                    <span aria-hidden="true">⌄</span>
                  </label>
                </td>
              </tr>
            })}
            {filteredRecords.length === 0 && <tr><td colSpan={8} className="rm-travel-empty">검색 조건에 맞는 기록이 없습니다.</td></tr>}
          </tbody>
        </table>
      </div>
    </section>

    <aside className="rm-travel-guideline">
      <div><strong>365일 기준 안내</strong><p>출국일과 귀국일 모두 해외 체류일수에 포함됩니다. 국내 체류가 14일 이내인 재출국은 체류 기간이 이어지는 것으로 계산하며, 365일 이상 연속 해외 체류 시 보류자 전환 여부를 검토합니다. 관리 상태는 담당자가 직접 변경할 수 있습니다.</p></div>
      <small>※ 화면 확인용 예시 데이터입니다. 실제 행정 처리 전 관련 규정과 연동 데이터를 확인하세요.</small>
    </aside>

    {showForm && <div className="rm-travel-modal-backdrop" role="presentation" onMouseDown={event => { if (event.target === event.currentTarget) setShowForm(false) }}>
      <section className="rm-travel-modal" role="dialog" aria-modal="true" aria-labelledby="rm-travel-modal-title">
        <header><div><p>출입국 관리</p><h2 id="rm-travel-modal-title">출입국 기록 등록</h2></div><button type="button" aria-label="닫기" onClick={() => setShowForm(false)}>×</button></header>
        <form onSubmit={submitRecord}>
          <div className="rm-travel-form-grid">
            <label>이름<input required value={draft.name} onChange={event => setDraft({ ...draft, name: event.target.value })} placeholder="홍길동" /></label>
            <label>군번<input required value={draft.serviceNumber} onChange={event => setDraft({ ...draft, serviceNumber: event.target.value })} placeholder="24-0000" /></label>
            <label>출국 국가<select value={draft.country} onChange={event => setDraft({ ...draft, country: event.target.value })}>{['미국','일본','독일','캐나다','호주','영국','기타'].map(country => <option key={country}>{country}</option>)}</select></label>
            <label>출국일<input required type="date" value={draft.departureDate} onChange={event => setDraft({ ...draft, departureDate: event.target.value })} /></label>
            <label>귀국 예정일<input required type="date" value={draft.expectedReturnDate} onChange={event => setDraft({ ...draft, expectedReturnDate: event.target.value })} /></label>
            <label>실제 귀국일 <small>미귀국 상태라면 비워두세요.</small><input type="date" value={draft.actualReturnDate} onChange={event => setDraft({ ...draft, actualReturnDate: event.target.value })} /></label>
          </div>
          <footer><button type="button" onClick={() => setShowForm(false)}>취소</button><button type="submit">기록 추가</button></footer>
        </form>
      </section>
    </div>}
  </main>
})
