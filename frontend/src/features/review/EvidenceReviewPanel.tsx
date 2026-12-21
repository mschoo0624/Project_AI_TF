import { useEffect, useState } from 'react'
import { API_BASE, CLASSIFIER_BASE, allowsOngoingHold, analysisComplete, correctDecision, decide, fieldValue, jsonRequest, loadCatalog, notifyReviewChanged, request, requestConfirmation, submissionDates, validApprovalScope,
  type ApprovalScope, type ExtractedField, type FieldDefinitions, type Proof, type ReviewContext, type Submission } from './classifierApi'

import { applyApprovalContext, editApprovalScope, type ApprovalDraft } from './approvalScope'
import ProvisionDialog from './ProvisionDialog'
import { birthReviewMessage } from './birthInformation'
import { discardReviewDraft, reviewDraftChecks, saveReviewDraft } from './reviewDrafts'

const labels: Record<string, string> = { subject_name: '성명', subject_birth_date: '생년월일', patient_resident_number: '주민등록번호' }
const DEMO_TRAINING_DATES = '2027년 1월 11일 ~ 1월 13일'
const DEMO_TRAINING_START = '2027-01-11'
const DEMO_TRAINING_END = '2027-01-13'
const dateLabels = { start_date: '적용 시작일', end_date: '적용 종료일' } as const
type DateField = keyof typeof dateLabels
const compact = (value: string) => value.replace(/\s+/g, '')
function showsFieldWarning(field?: ExtractedField) {
  return field?.value != null && String(field.value).trim() !== ''
    && ['invalid', 'conflicting', 'unresolved'].includes(field.status)
}
function displayValue(item: Submission, key: string) {
  const value = fieldValue(item, key)
  return ['medical_institution', 'doctor_license', 'certificate_registration_number', 'certificate_serial_number'].includes(key) ? compact(value) : value
}

export default function EvidenceReviewPanel({ submission, onHighlight, onDone, onOpenAnalysis, onCorrected, onCancel, active = true }: {
  submission: Submission; onHighlight: (proof: Proof[]) => void; onDone: (label: string, changed: boolean) => void; onOpenAnalysis: (id: string) => void; active?: boolean
  onCorrected?: (saved: Submission) => void; onCancel?: () => void
}) {
  const correcting = !!onCorrected
  const withDraft = (value: Submission) => correcting || value.status !== 'pending' ? value : { ...value, review_checks: reviewDraftChecks(value) }
  const [item, setItem] = useState(() => withDraft(submission))
  const [previousSubmission, setPreviousSubmission] = useState(submission)
  const [definitions, setDefinitions] = useState<FieldDefinitions>({})
  const [comparison, setComparison] = useState<ReviewContext | null>(null)
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState('')
  const [note, setNote] = useState(submission.note ?? '')
  const [changeReason, setChangeReason] = useState('')
  const [decision, setDecision] = useState<'approved' | 'declined' | ''>(submission.status === 'approved' || submission.status === 'declined' ? submission.status : '')
  const [number, setNumber] = useState('')
  const [showProvisions, setShowProvisions] = useState(false)
  const [approvalScope, setApprovalScope] = useState<ApprovalDraft | null>(null)
  const [hoveredDate, setHoveredDate] = useState<DateField | null>(null)
  const [focusedDate, setFocusedDate] = useState<DateField | null>(null)
  const activeDate = hoveredDate ?? focusedDate
  const startDate = approvalScope?.start_date ?? ''
  const endDate = approvalScope?.end_date ?? ''
  const supportsOngoing = allowsOngoingHold(item.application_type)
  const ongoing = supportsOngoing && approvalScope?.end_date === null
  const educationId = approvalScope?.education_record_id ?? ''
  const [overlapResult, setOverlapResult] = useState<{ id: string; extraction: Submission['extraction']; overlaps: boolean } | null>(null)
  if (submission !== previousSubmission) {
    setPreviousSubmission(submission)
    if (!correcting && (submission.review_revision > item.review_revision || submission.analysis_state !== item.analysis_state || submission.status !== item.status || (!item.military_number && submission.military_number))) setItem(withDraft(submission))
  }
  const itemId = item.id
  const extraction = item.extraction
  const complete = analysisComplete(item)
  useEffect(() => {
    const reset = () => setItem(current => current.status === 'pending' ? { ...current, review_checks: {} } : current)
    window.addEventListener('review-drafts-reset', reset)
    return () => window.removeEventListener('review-drafts-reset', reset)
  }, [])
  const trainingOverlap = complete && overlapResult?.id === itemId && overlapResult.extraction === extraction && overlapResult.overlaps
  useEffect(() => {
    const controller = new AbortController()
    if (active && complete) {
      request<{ overlaps: boolean }>(`${CLASSIFIER_BASE}/submissions/${itemId}/training-overlap?start=${DEMO_TRAINING_START}&end=${DEMO_TRAINING_END}`, { signal: controller.signal })
        .then(result => { if (!controller.signal.aborted) setOverlapResult({ id: itemId, extraction, overlaps: result.overlaps }) })
        .catch(() => { /* Missing or unavailable date evidence remains 확인 필요. */ })
    }
    return () => controller.abort()
  }, [itemId, extraction, complete, active])
  const trainingDates = <div className="review-db-comparison"><strong>확인된 훈련 날짜</strong><p>{DEMO_TRAINING_DATES} <span className={trainingOverlap ? 'review-match' : 'review-institution-unverified'}>{trainingOverlap ? '날짜 겹침' : '확인 필요'}</span></p></div>
  useEffect(() => {
    if (!active || !complete) return
    const controller = new AbortController()
    Promise.all([loadCatalog<FieldDefinitions>('field-definitions'), request<ReviewContext>(`${API_BASE}/postponements/submissions/${item.id}/review-context`, { signal: controller.signal })])
      .then(([fields, profile]) => { if (!controller.signal.aborted) {
        setDefinitions(fields); setComparison(profile)
        setApprovalScope(current => applyApprovalContext(current, profile))
      } })
      .catch(e => { if (!controller.signal.aborted) setError(String(e)) })
    return () => controller.abort()
  }, [item.id, item.military_number, item.application_type, item.analysis_completed_at, complete, active])
  const run = async (action: () => Promise<void>) => {
    setBusy(true); setError('')
    try { await action() } catch (e) { setError(e instanceof Error ? e.message : String(e)) }
    finally { setBusy(false) }
  }
  const check = (id: string, value: boolean) => {
    const checks = { ...item.review_checks, [id]: value }
    if (!correcting) saveReviewDraft(item, checks)
    setItem({ ...item, review_checks: checks })
  }
  const allChecked = item.review_items.length > 0 && item.review_items.every(entry => item.review_checks[entry.id])
  const validScope = validApprovalScope(item.application_type, approvalScope)
  const selectedTraining = comparison?.trainings.find(training => training.id === educationId)
  const suggestion = approvalScope?.initialSuggestion
  const highlightDate = (field: DateField | null) => onHighlight(field ? suggestion?.date_evidence?.[field]?.evidence ?? [] : [])
  const updateScope = (changes: Partial<ApprovalScope>) => setApprovalScope(current => editApprovalScope(current, changes))
  const chooseTraining = (value: string) => {
    updateScope({ education_record_id: value ? Number(value) : null })
  }
  const finalDecision = (decision: 'approved' | 'declined') => {
    if (decision === 'approved' && !validScope) { setError('실제 적용 시작일과 종료일을 확인하세요.'); return }
    if (!window.confirm(`${item.applicant_name || '선택한 신청자'}의 신청을 ${decision === 'approved' ? '최종 승인' : '반려'}하시겠습니까?`)) return
    void run(async () => { await decide(item, decision, note, decision === 'approved'
      ? { start_date: startDate, end_date: ongoing ? null : endDate, education_record_id: educationId ? Number(educationId) : null } : undefined)
      discardReviewDraft(item.id)
      onDone(decision === 'approved' ? '승인' : '반려', true) })
  }
  const saveCorrection = () => {
    if (!decision) return
    if (!window.confirm(`${item.applicant_name || '선택한 신청자'}의 처리 결과를 ${decision === 'approved' ? '승인으로' : '반려로'} 저장하시겠습니까?\n기존 처리 결과와 수정 내용은 이력에 보존됩니다.`)) return
    void run(async () => {
      const saved = await correctDecision(item, decision, changeReason, note, decision === 'approved'
        ? { start_date: startDate, end_date: ongoing ? null : endDate, education_record_id: educationId ? Number(educationId) : null } : undefined)
      onHighlight([])
      onCorrected?.(saved)
    })
  }
  if (item.reanalysis && !analysisComplete(item)) return <div className="review-action-body" role="status">
    {['queued', 'analyzing'].includes(item.analysis_state ?? '') ? 'AI가 문서를 재검토 중입니다' : item.analysis_state === 'cancelled' ? '문서 재검토가 취소되었습니다.' : '문서 재검토에 실패했습니다.'}
    {['failed', 'cancelled'].includes(item.analysis_state ?? '') && <button type="button" onClick={() => onOpenAnalysis(item.id)}>서류 AI 판정에서 다시 분석</button>}
  </div>
  return <div className="review-action-body">
    <h3>{item.applicant_name || '성명 미확인'} · {item.reason_category}</h3>
    <p className="review-muted">{submissionDates(item)}</p>
    {correcting && <h4>처리 결과 수정</h4>}
    {!item.military_number && (correcting ? <p>대상자가 연결되지 않은 문서는 반려 내용만 수정할 수 있습니다.</p> : <div className="review-reason-picker"><p>본인확인을 위해 대상자를 연결하세요.</p><input aria-label="연결할 군번" value={number} onChange={e => setNumber(e.target.value)} placeholder="군번" /><button type="button" disabled={busy || !number.trim()} onClick={() => void run(async () => {
      const result = await request<{ submission: Submission; message: string }>(`${API_BASE}/postponements/resolve-applicant`, jsonRequest('POST', { submission_id: item.id, military_number: number.trim() }))
      if (!result.submission.military_number) throw new Error(result.message)
      setItem(result.submission); notifyReviewChanged()
    })}>대상자 연결</button></div>)}
    <p>각 근거를 원본과 대조한 뒤 직접 체크하세요. 항목에 마우스를 올리거나 초점을 두면 PDF의 근거 위치가 표시됩니다.</p>
    {item.review_items.map(entry => {
      const birthLink = entry.fields.includes('subject_birth_date') ? item.verification?.checks.find(check => check.id === 'birth_information_link') : undefined
      const fields = entry.fields.includes('subject_birth_date') ? [...entry.fields, 'patient_resident_number'] : entry.fields
      const proofs = fields.flatMap(key => item.extraction.fields[key]?.evidence ?? [])
      const showsTrainingDates = entry.id === 'dates' || !!entry.context_fields?.length
      const birthWarning = fields.includes('subject_birth_date') ? birthReviewMessage(item, birthLink) : null
      const showsBirthWarning = !!birthWarning
      const nameMismatch = !!entry.person_fields && !!comparison?.person && !!item.extraction.fields.subject_name?.value
        && compact(String(item.extraction.fields.subject_name.value)) !== compact(comparison.person.name)
      const hasError = nameMismatch
        || (entry.id === 'eligibility' && item.verification?.result === 'not_met')
      const needsReview = entry.id === 'issuer' || !fields.length || fields.some(key => showsFieldWarning(item.extraction.fields[key]))
        || showsBirthWarning
        || (!!entry.person_fields && !comparison?.person)
        || (showsTrainingDates && !trainingOverlap)
        || (entry.id === 'eligibility' && (!item.verification || ['insufficient', 'review_required'].includes(item.verification.result)))
      const tone = hasError ? 'error' : needsReview ? 'warning' : null
      return <section key={entry.id} className={`review-evidence-check${tone ? ` review-evidence-check--${tone}` : ''}`} onMouseEnter={() => onHighlight(proofs)} onMouseLeave={() => onHighlight([])} onFocus={() => onHighlight(proofs)} onBlur={e => { if (!e.currentTarget.contains(e.relatedTarget as Node)) onHighlight([]) }}>
        <label><input type="checkbox" checked={!!item.review_checks[entry.id]} disabled={busy || (!correcting && item.status !== 'pending')} onChange={e => void check(entry.id, e.target.checked)} />{entry.label}</label>
        {!item.review_checks[entry.id] && <>
        <table className="review-evidence-table" aria-label={`${entry.label} 근거 대조`}>
          <colgroup><col style={{ width: '40%' }} /><col style={{ width: '60%' }} /></colgroup>
          <thead><tr><th scope="col">항목</th><th scope="col">문서 내용</th></tr></thead>
          <tbody>{fields.length ? fields.map(key => <tr key={key} tabIndex={0}
            onMouseEnter={e => { e.stopPropagation(); onHighlight(key === 'subject_birth_date' ? birthLink?.evidence ?? item.extraction.fields[key]?.evidence ?? [] : item.extraction.fields[key]?.evidence ?? []) }}
            onMouseLeave={e => {
              const section = e.currentTarget.closest('.review-evidence-check')
              onHighlight(e.relatedTarget instanceof Node && section?.contains(e.relatedTarget) ? proofs : [])
            }}
            onFocus={e => { e.stopPropagation(); onHighlight(key === 'subject_birth_date' ? birthLink?.evidence ?? item.extraction.fields[key]?.evidence ?? [] : item.extraction.fields[key]?.evidence ?? []) }}>
            <th scope="row">{labels[key] ?? definitions[key]?.label ?? key}</th>
            <td><span className={key === 'subject_birth_date' ? 'review-birth-value' : undefined}>{displayValue(item, key)}{key === 'subject_birth_date' && birthLink?.values?.subject_birth_date != null && item.extraction.fields.patient_resident_number?.value != null && <> (주민번호로 연결: {String(birthLink.values.subject_birth_date).replace('??', '세기 미확인 · ')})</>}</span>{showsFieldWarning(item.extraction.fields[key]) && <strong className="review-evidence-warning"> · 확인 필요</strong>}</td>
          </tr>) : <tr><th scope="row">{entry.label}</th><td>별도 추출 정보 없음 — 원본 확인 필요</td></tr>}</tbody>
        </table>
        {entry.description && <p>{entry.description}</p>}
        {entry.id === 'issuer' && <div className="review-db-comparison">
          <p onMouseEnter={() => onHighlight(item.extraction.fields.medical_institution?.evidence ?? item.extraction.fields.issuer_name?.evidence ?? [])} onMouseLeave={() => onHighlight(proofs)}>기관이름: {item.extraction.fields.medical_institution?.value ? displayValue(item, 'medical_institution') : fieldValue(item, 'issuer_name')} <span className="review-institution-unverified">(확인 필요)</span></p>
          <p onMouseEnter={() => onHighlight([])} onMouseLeave={() => onHighlight(proofs)}>주소: —</p>
          <p onMouseEnter={() => onHighlight([])} onMouseLeave={() => onHighlight(proofs)}>링크: —</p>
        </div>}
        {showsBirthWarning && <p className="review-evidence-warning" role="alert">{birthWarning}</p>}
        {entry.person_fields && <div className="review-db-comparison"><strong>등록 병사 정보</strong>{comparison?.person ? <>
          <p>성명: {comparison.person.name} {item.extraction.fields.subject_name?.value && <span className={nameMismatch ? 'review-mismatch' : 'review-match'}>{compact(String(item.extraction.fields.subject_name.value)) === compact(comparison.person.name) ? '일치' : '불일치'}</span>}</p>
          <p>군번: {comparison.person.military_number}</p><p>군별: {comparison.person.branch}</p>
          <p>문서 생년월일: {String(birthLink?.values?.subject_birth_date ?? item.extraction.fields.subject_birth_date?.value ?? '—')}</p>
        </> : <p>연결된 병사 정보가 없습니다.</p>}</div>}
        {showsTrainingDates ? trainingDates : null}
        {entry.id === 'eligibility' && <p>신청 사유: {item.reason_category}<br />AI 검증: {item.verification?.result_label ?? '미검증'}</p>}
        {!proofs.some(proof => proof.bbox) && <small>위치 정보가 없는 항목은 원본을 직접 확인하세요.</small>}
        </>}
      </section>
    })}
    {!item.review_items.some(entry => entry.id === 'dates' || entry.context_fields?.length) && trainingDates}
    <div className="review-reference-actions"><button type="button" className="review-document-link" onClick={() => setShowProvisions(true)}>검증 결과·관련 조항</button>{!correcting && <button type="button" className="review-document-link" onClick={() => onOpenAnalysis(item.id)}>서류 AI 판정 재검증</button>}</div>
    {showProvisions && <ProvisionDialog applicationType={item.application_type} result={item.verification} onClose={() => setShowProvisions(false)} />}
    {correcting && <fieldset className="review-correction-choice" disabled={busy}>
      <legend>변경할 결과</legend>
      <label><input type="radio" name={`decision-${item.id}`} value="approved" checked={decision === 'approved'} disabled={!item.military_number} onChange={() => setDecision('approved')} />승인</label>
      <label><input type="radio" name={`decision-${item.id}`} value="declined" checked={decision === 'declined'} onChange={() => setDecision('declined')} />반려</label>
    </fieldset>}
    <fieldset className="review-approval-scope" disabled={busy || !comparison || (correcting && decision !== 'approved')}>
      <legend>실제 보류·연기 적용 범위</legend>
      <label>대상 훈련<select aria-label="대상 훈련" value={educationId} onChange={event => chooseTraining(event.target.value)}>
        <option value="">입력한 기간 내 전체 훈련</option>
        {comparison?.trainings.map(training => <option key={training.id} value={training.id}>
          {training.training_year ? `${training.training_year}년 · ` : ''}{training.training_type}{training.training_round ? ` ${training.training_round}차` : ''} · {training.start_date ?? training.scheduled_date ?? '일정 미등록'}{training.end_date && training.end_date !== training.start_date ? ` ~ ${training.end_date}` : ''}
        </option>)}
      </select></label>
      {selectedTraining && <button type="button" className="review-scope-link" disabled={!selectedTraining.start_date && !selectedTraining.end_date} onClick={() => updateScope({
        start_date: selectedTraining.start_date ?? '', end_date: selectedTraining.end_date ?? '',
      })}>선택한 훈련 일정으로 입력</button>}
      {supportsOngoing && <label className="review-scope-ongoing"><input type="checkbox" aria-label="재직 중 보류" checked={ongoing}
        onChange={event => updateScope({ end_date: event.target.checked ? null : '' })} />재직 중 · 보류사유 해소일까지</label>}
      <div>{(['start_date', 'end_date'] as const).map(field => {
        const evidence = suggestion?.date_evidence?.[field]
        const originalValue = evidence?.value ?? suggestion?.[field] ?? ''
        const currentValue = field === 'start_date' ? startDate : endDate
        const tooltipId = `approval-${item.id}-${field}-evidence`
        return <label key={field} className="review-scope-date"
          onMouseEnter={() => { setHoveredDate(field); highlightDate(field) }}
          onMouseLeave={() => { setHoveredDate(null); highlightDate(focusedDate) }}
          onFocus={() => { setFocusedDate(field); if (!hoveredDate) highlightDate(field) }}
          onBlur={event => { if (!event.currentTarget.contains(event.relatedTarget as Node)) { setFocusedDate(null); highlightDate(hoveredDate) } }}
          onKeyDown={event => { if (event.key === 'Escape') { setHoveredDate(null); setFocusedDate(null); onHighlight([]) } }}>
          {dateLabels[field]}<input aria-label={dateLabels[field]} aria-describedby={tooltipId} type="date"
            disabled={field === 'end_date' && ongoing} required={field !== 'end_date' || !ongoing} value={currentValue}
            max={field === 'start_date' ? endDate || undefined : undefined} min={field === 'end_date' ? startDate || undefined : undefined}
            onChange={event => updateScope({ [field]: event.target.value })} />
          <span id={tooltipId} className="review-date-tooltip" role="tooltip" hidden={activeDate !== field}>
            <strong>최초 추천 {field === 'start_date' ? '시작일' : '종료일'}: {originalValue || (field === 'end_date' && suggestion?.ongoing ? '보류사유 해소일까지' : '확인 필요')}</strong>
            <span>{evidence?.basis || suggestion?.basis || '추천 날짜가 없습니다. 적용 날짜를 직접 확인하세요.'}</span>
            {currentValue !== originalValue && <span>현재 입력: {currentValue || '미입력'} · 최초 추천과 다릅니다.</span>}
          </span>
        </label>
      })}</div>
      {ongoing && <small>퇴직·면직 등으로 해당 신분을 상실한 날까지 적용합니다. 보류사유가 해소되면 처리 결과의 종료일을 수정하고 해소 신고를 확인하세요.</small>}
      {suggestion && <section aria-label="적용 기간 추천 근거">
        <small><strong>{suggestion.status === 'suggested' ? '적용 기간 추천' : suggestion.status === 'partial' ? '일부 날짜 추천' : '기간 확인 필요'}</strong> · {suggestion.basis}</small>
        {suggestion.provision && <small>관련 조항: {suggestion.provision}</small>}
        {suggestion.warnings.map((warning, index) => <small key={index}><span className="review-evidence-warning">{warning}</span></small>)}
        {suggestion.sources.filter(source => source.evidence.length > 0).map(source => <button key={source.field} type="button" className="review-scope-link"
          onMouseEnter={() => onHighlight(source.evidence)} onMouseLeave={() => onHighlight([])} onFocus={() => onHighlight(source.evidence)} onBlur={() => onHighlight([])}
          onClick={() => onHighlight(source.evidence)}>{source.label} 근거</button>)}
      </section>}
      <small>추천 날짜는 처음 한 번만 입력됩니다. 날짜에 마우스를 올리거나 초점을 두면 최초 계산 근거를 확인할 수 있으며, 담당자가 직접 수정할 수 있습니다.</small>
      {startDate && endDate && startDate > endDate && <small role="alert" className="review-evidence-warning">종료일은 시작일 이후여야 합니다.</small>}
    </fieldset>
    <label className="review-decision-note">비고<textarea value={note} disabled={busy} maxLength={2000} onChange={e => setNote(e.target.value)} /></label>
    {correcting ? <>
      <label className="review-decision-note review-correction-reason">수정 사유<textarea value={changeReason} disabled={busy} maxLength={2000} required onChange={event => setChangeReason(event.target.value)} /></label>
      <div className="review-actions"><button className="approve" type="button" disabled={busy || !complete || !decision || !changeReason.trim() || (decision === 'approved' && (!allChecked || !item.military_number || !validScope))} onClick={saveCorrection}>수정 저장</button><button type="button" disabled={busy} onClick={onCancel}>취소</button></div>
    </> : <div className="review-actions"><button className="approve" type="button" disabled={busy || !analysisComplete(item) || !allChecked || !item.military_number || !validScope} onClick={() => finalDecision('approved')}>최종승인</button><button className="reject" type="button" disabled={busy} onClick={() => finalDecision('declined')}>반려</button><button className="verify" type="button" disabled={busy || !note.trim()} onClick={() => void run(async () => {
      await requestConfirmation(item.id, note)
      onDone('확인요청', false)
    })}>확인요청</button></div>}
    {error && <p role="alert" className="review-action-error">{error}{correcting ? <button type="button" disabled={busy} onClick={onCancel}>수정 취소·최신 결과 보기</button> : <button type="button" onClick={() => void run(async () => setItem(await request<Submission>(`${CLASSIFIER_BASE}/submissions/${item.id}`)))}>검토 상태 새로고침</button>}</p>}
  </div>
}
