import { useState } from 'react'
import PanelDialog from '../../components/PanelDialog'
import { TRAINING_RESULT_STATES as results } from '../training/trainingHours.mjs'
import {
  CorrectionError, correctionRequest, correctionTitle, initialCorrection, previewRowIdentity,
  type CorrectionDraft, type CorrectionRecord, type ResultPreview,
} from './personResultCorrection'

const fields: Record<string, string> = {
  id: '기록 번호', person_id: '군번', education_year: '복무연차', service_year: '복무연차',
  training_year: '훈련연도', scheduled_date: '훈련일', training_type: '훈련유형',
  training_round: '차수', attendance_status: '결과', training_hours: '인정시간', notes: '메모',
  version: '자료 버전', source_kind: '기록 구분', schedule_id: '일정 번호',
  confirmed_by: '확정 담당자', confirmed_at: '확정 시각', updated_at: '변경 시각',
  recalculated_at: '재계산 시각', created_at: '생성 시각', origin_year: '발생 연차',
  origin_round: '발생 차수', current_round: '현재 차수', original_hours: '발생시간',
  imported_hours: '기존 이월시간', remaining_hours: '잔여시간', status: '상태',
  reason_code: '사유', converted_from_type: '전환 전 유형', carryover_id: '이월 번호',
  education_id: '훈련 기록 번호', hours: '시간', required_hours: '필요시간',
  counted_hours: '이수시간', credited_hours: '인정시간', unmet_hours: '미충족시간',
  carryover_status: '이월 상태', needs_review_reason: '확인 사유',
}
const display = (value: unknown) => value === null || value === undefined ? '없음'
  : typeof value === 'boolean' ? value ? '예' : '아니오' : String(value)

export default function PersonResultEditor({ person, record, onClose, onSaved, onRefresh }: {
  person: string; record: CorrectionRecord; onClose: () => void; onSaved: () => void
  onRefresh: () => Promise<CorrectionRecord | null>
}) {
  const [draft, setDraft] = useState(() => initialCorrection(record))
  const [currentRecord, setCurrentRecord] = useState(record)
  const [preview, setPreview] = useState<ResultPreview | null>(null)
  const [approved, setApproved] = useState(false)
  const [busy, setBusy] = useState(false)
  const [failure, setFailure] = useState<CorrectionError | null>(null)
  const [retry, setRetry] = useState<'preview' | 'confirm'>('preview')
  const [copied, setCopied] = useState(false)
  const [copyError, setCopyError] = useState('')
  const update = (next: CorrectionDraft) => { setDraft(next); setPreview(null) }
  const updateEntry = (next: Partial<CorrectionDraft['entry']>) => update({ ...draft, entry: { ...draft.entry, ...next } })
  const close = () => { if (!busy) onClose() }
  const run = async (action: 'preview' | 'confirm') => {
    setBusy(true); setFailure(null); setRetry(action); setCopied(false); setCopyError('')
    try {
      if (action === 'preview') {
        const data = await correctionRequest<ResultPreview>(person, action, draft)
        if (typeof data.preview_token !== 'string' || !Array.isArray(data.changes) || !data.before || !data.after) {
          throw new CorrectionError('미리보기 응답을 확인하지 못했습니다. 다시 시도해 주세요.', 502, '')
        }
        setPreview(data)
        setApproved(false)
      } else {
        if (!preview || !approved) throw new CorrectionError('저장 전 변경 행을 확인하고 승인해 주세요.', 409, '')
        const data = await correctionRequest<{ updated: unknown[] }>(person, action, draft, preview.preview_token)
        if (!Array.isArray(data.updated) || data.updated.length !== 1) {
          throw new CorrectionError('저장 결과를 확인하지 못했습니다. 같은 요청으로 다시 확인해 주세요.', 502, '')
        }
        onSaved()
      }
    } catch (error) {
      setFailure(error instanceof CorrectionError ? error : new CorrectionError('처리 결과를 확인하지 못했습니다. 입력은 유지됩니다. 다시 시도해 주세요.', 502, ''))
    } finally { setBusy(false) }
  }
  const refresh = async () => {
    setBusy(true)
    try {
      const latest = await onRefresh()
      if (!latest) throw new CorrectionError('선택한 기록을 찾을 수 없습니다. 창을 닫고 인원 정보를 다시 불러와 주세요.', 404, '')
      setDraft(current => ({ ...current, idempotency_key: crypto.randomUUID(),
        entry: { ...current.entry, expected_version: latest.version } }))
      setCurrentRecord(latest)
      setPreview(null); setFailure(null)
    } catch (error) {
      setFailure(error instanceof CorrectionError ? error : new CorrectionError('최신 자료를 불러오지 못했습니다. 입력은 유지됩니다. 다시 시도해 주세요.', 502, ''))
    } finally { setBusy(false) }
  }
  return <>
    <PanelDialog title={`${currentRecord.education_year}년차 훈련 결과 수정`} className="rm-result-dialog" onClose={close}>
      <div className="rm-result-dialog-body">
        <p>{currentRecord.training_type} · {currentRecord.training_round}차 · {currentRecord.scheduled_date ?? '일정 미부과'}</p>
        <p>인정시간은 백엔드의 연간 허용시간과 일정 상한으로 검증합니다. 미리보기만으로는 저장되지 않습니다.</p>
        <fieldset disabled={busy || Boolean(preview)} className="rm-result-fields">
          <label>결과<select aria-label="결과" value={draft.entry.attendance_status} onChange={event => updateEntry({ attendance_status: event.target.value })}>
            {!results.includes(draft.entry.attendance_status) && <option value={draft.entry.attendance_status}>결과 선택</option>}
            {results.map(result => <option key={result}>{result}</option>)}
          </select></label>
          <label>인정시간<input type="number" min="0" step="1" value={draft.entry.training_hours}
            onChange={event => updateEntry({ training_hours: Number(event.target.value) })} /></label>
          <label className="rm-result-check"><input type="checkbox" checked={draft.entry.override_allowance}
            onChange={event => updateEntry({ override_allowance: event.target.checked })} />시간 초과 허용</label>
          {draft.entry.override_allowance && <label>초과 허용 사유<input maxLength={1000} value={draft.entry.override_reason}
            onChange={event => updateEntry({ override_reason: event.target.value })} /></label>}
          <label className="wide">메모<textarea aria-label="메모" maxLength={2000} value={draft.entry.notes} onChange={event => updateEntry({ notes: event.target.value })} /></label>
          <label>정정 사유{currentRecord.correction_reason_required ? ' (필수)' : ''}<input maxLength={1000} value={draft.correction_reason}
            onChange={event => update({ ...draft, correction_reason: event.target.value })} /></label>
          <label>불참 정정 사유<input maxLength={1000} value={draft.entry.reversal_reason ?? ''}
            onChange={event => updateEntry({ reversal_reason: event.target.value || null })} /></label>
        </fieldset>
        {preview && <section className="rm-result-preview" aria-label="저장 전 변경 미리보기">
          <h3>저장 전 변경 미리보기</h3>
          <p>기준: {new Date(preview.as_of).toLocaleString('ko-KR')} · {preview.timestamp_note}</p>
          <table><caption>현재 연도와 내년 예상시간</caption><thead><tr><th>항목</th><th>변경 전</th><th>변경 후</th></tr></thead><tbody>
            {(['required_hours', 'recognized_hours', 'remaining_hours'] as const).map(key => <tr key={key}>
              <th>{({ required_hours: '올해 필요시간', recognized_hours: '올해 인정시간', remaining_hours: '올해 잔여시간' })[key]}</th>
              <td>{preview.before.current_hours[key]}시간</td><td>{preview.after.current_hours[key]}시간</td>
            </tr>)}
            <tr><th>{preview.after.target_year}년 예상 이월</th><td>{preview.before.projected_carryover_hours}시간</td><td>{preview.after.projected_carryover_hours}시간</td></tr>
          </tbody></table>
          <table><caption>연차별 영향</caption><thead><tr><th>연차</th><th>필요시간 전 → 후</th><th>인정시간 전 → 후</th><th>잔여시간 전 → 후</th></tr></thead><tbody>
            {preview.after.years.filter(year => year.service_year > 0).map(year => {
              const old = preview.before.years.find(item => item.service_year === year.service_year)
              return <tr key={year.service_year}><th>{year.service_year}년차</th><td>{old?.required_hours ?? '-'} → {year.required_hours}</td>
                <td>{old?.recognized_hours ?? '-'} → {year.recognized_hours}</td><td>{old?.remaining_hours ?? '-'} → {year.remaining_hours}</td></tr>
            })}
          </tbody></table>
          <h3>변경되는 행 ({preview.changes.length}건)</h3>
          {preview.changes.map(change => <details key={`${change.table}-${change.key}`} open>
            <summary>{change.label} · {previewRowIdentity(change)} · {change.before ? change.after ? '변경' : '삭제' : '생성'}</summary>
            <table><thead><tr><th>항목</th><th>변경 전</th><th>변경 후</th></tr></thead><tbody>
              {[...new Set([...Object.keys(change.before ?? {}), ...Object.keys(change.after ?? {})])]
                .filter(key => change.before?.[key] !== change.after?.[key])
                .map(key => <tr key={key}><th>{fields[key] ?? key}</th><td>{display(change.before?.[key])}</td><td>{display(change.after?.[key])}</td></tr>)}
            </tbody></table>
          </details>)}
          <label className="rm-preview-approval"><input type="checkbox" checked={approved}
            onChange={event => setApproved(event.target.checked)} />위 변경 행과 이월·연간 집계 영향을 확인했습니다.</label>
        </section>}
      </div>
      <footer><button type="button" disabled={busy} onClick={close}>취소</button>
        {preview ? <><button type="button" disabled={busy} onClick={() => setPreview(null)}>다시 수정</button>
          <button type="button" className="rm-btn-primary" disabled={busy || !approved} onClick={() => void run('confirm')}>{busy ? '저장 중…' : '변경 행 확인 · 저장'}</button></>
          : <button type="button" className="rm-btn-primary" disabled={busy} onClick={() => void run('preview')}>{busy ? '검토 중…' : '변경 미리보기'}</button>}
      </footer>
    </PanelDialog>
    {failure && <PanelDialog title={correctionTitle(failure.status)} className="rm-result-dialog rm-result-alert" alert onClose={() => setFailure(null)}>
      <div className="rm-result-dialog-body"><p>{failure.message}</p><p>입력한 결과와 메모는 유지됩니다.
        {failure.status === 409 ? ' 최신 기록을 확인한 뒤 다시 미리보기를 검토해 주세요.' : ' 사유를 확인하고 다시 시도해 주세요.'}</p>
        {failure.requestId && <p>요청 번호: {failure.requestId} <button type="button" onClick={async () => {
          try { await navigator.clipboard.writeText(failure.requestId); setCopied(true) }
          catch { setCopyError('복사하지 못했습니다. 요청 번호를 직접 선택해 복사해 주세요.') }
        }}>{copied ? '복사됨' : '복사'}</button>{copyError && <span role="alert">{copyError}</span>}</p>}
      </div>
      <footer><button type="button" disabled={busy} onClick={() => setFailure(null)}>닫기</button>
        {failure.status === 409 ? <button type="button" disabled={busy} onClick={() => void refresh()}>최신 자료 확인</button>
          : ![401, 403, 404, 422].includes(failure.status) && <button type="button" disabled={busy} onClick={() => void run(retry)}>다시 시도</button>}
      </footer>
    </PanelDialog>}
  </>
}
