import { useState, type FormEvent } from 'react'
import PanelDialog from '../../components/PanelDialog'
import { authenticatedFetch } from '../auth/auth'
import { TRAINING_TYPE_OPTIONS } from '../training/trainingRounds'

const resultOptions = ['이수', '참석', '무단불참', '연기', '보류']
const hourBearingResults = new Set(['이수', '참석'])
const API_BASE = import.meta.env.VITE_API_BASE_URL ?? '/api'

async function responseError(response: Response) {
  try {
    const data = await response.json() as { detail?: unknown }
    if (typeof data.detail === 'string') return data.detail
    if (Array.isArray(data.detail)) {
      const messages = data.detail.map(item => {
        if (typeof item !== 'object' || item === null || !('msg' in item)) return String(item)
        const message = String(item.msg)
        const location = 'loc' in item && Array.isArray(item.loc) ? item.loc.map(String).join('.') : ''
        return location ? `${location}: ${message}` : message
      })
      if (messages.length) return messages.join('; ')
    }
    if (typeof data.detail === 'object' && data.detail !== null && 'message' in data.detail) {
      return String(data.detail.message)
    }
  } catch {
    return '훈련 기록을 추가하지 못했습니다. 응답을 확인할 수 없습니다.'
  }
  return '훈련 기록을 추가하지 못했습니다.'
}

export default function TrainingRecordCreateDialog({ person, serviceYear, planned, trainingTypes, onClose, onSaved }: {
  person: string
  serviceYear: number
  planned: boolean
  trainingTypes: string[]
  onClose: () => void
  onSaved: () => void
}) {
  const [trainingType, setTrainingType] = useState(trainingTypes[0] ?? '기본훈련')
  const [trainingRound, setTrainingRound] = useState(1)
  const [attendanceStatus, setAttendanceStatus] = useState(planned ? 'scheduled' : '이수')
  const [scheduledDate, setScheduledDate] = useState('')
  const [trainingHours, setTrainingHours] = useState('0')
  const [notes, setNotes] = useState('')
  const [failure, setFailure] = useState('')
  const [busy, setBusy] = useState(false)
  const today = new Date()
  const todayInput = `${today.getFullYear()}-${String(today.getMonth() + 1).padStart(2, '0')}-${String(today.getDate()).padStart(2, '0')}`
  const tomorrow = new Date(today)
  tomorrow.setDate(tomorrow.getDate() + 1)
  const tomorrowInput = `${tomorrow.getFullYear()}-${String(tomorrow.getMonth() + 1).padStart(2, '0')}-${String(tomorrow.getDate()).padStart(2, '0')}`

  const submit = async (event: FormEvent<HTMLFormElement>) => {
    event.preventDefault()
    setFailure('')
    const hours = planned || !hourBearingResults.has(attendanceStatus) ? 0 : Number(trainingHours)
    if (!planned && hourBearingResults.has(attendanceStatus)
      && (!Number.isInteger(hours) || hours <= 0)) {
      setFailure('이수 또는 참석 결과에는 1시간 이상의 인정시간이 필요합니다.')
      return
    }

    setBusy(true)
    try {
      const response = await authenticatedFetch(`${API_BASE}/reservists/${encodeURIComponent(person)}/training-hours`, {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({
          service_year: serviceYear,
          training_type: trainingType,
          training_round: trainingRound,
          attendance_status: attendanceStatus,
          training_hours: hours,
          scheduled_date: scheduledDate,
          notes: notes.trim() || null,
        }),
      })
      if (!response.ok) throw new Error(await responseError(response))
      onSaved()
    } catch (cause) {
      setFailure(cause instanceof Error ? cause.message : '훈련 기록을 추가하지 못했습니다.')
    } finally {
      setBusy(false)
    }
  }

  return <PanelDialog
    title={planned ? `${serviceYear}년차 훈련 예정 추가` : `${serviceYear}년차 훈련 기록 추가`}
    className="rm-result-dialog"
    onClose={() => { if (!busy) onClose() }}
  >
    <form className="rm-training-create-form" onSubmit={event => void submit(event)}>
      {planned && <p>예정 기록은 이수시간에 반영되지 않습니다. 훈련이 끝난 뒤 결과와 시간을 입력하세요.</p>}
      <label>훈련 유형<select value={trainingType} onChange={event => setTrainingType(event.target.value)} disabled={busy}>
        {[...new Set([...trainingTypes, ...TRAINING_TYPE_OPTIONS, trainingType])].map(type => <option key={type}>{type}</option>)}
      </select></label>
      <label>차수<select value={trainingRound} onChange={event => setTrainingRound(Number(event.target.value))} disabled={busy}>
        {[1, 2, 3].map(round => <option key={round} value={round}>{round}차</option>)}
      </select></label>
      <label>훈련일<input type="date" required value={scheduledDate} disabled={busy}
        min={planned ? tomorrowInput : undefined}
        max={planned ? undefined : todayInput}
        onChange={event => setScheduledDate(event.target.value)} /></label>
      {!planned && <>
        <label>결과<select value={attendanceStatus} onChange={event => setAttendanceStatus(event.target.value)} disabled={busy}>
          {resultOptions.map(result => <option key={result}>{result}</option>)}
        </select></label>
        <label>인정시간<input type="number" min="0" max="720" step="1" value={trainingHours} disabled={busy || !hourBearingResults.has(attendanceStatus)}
          onChange={event => setTrainingHours(event.target.value)} /></label>
      </>}
      <label className="wide">메모<textarea maxLength={2000} value={notes} disabled={busy}
        onChange={event => setNotes(event.target.value)} /></label>
      {failure && <p className="rm-create-training-error" role="alert">{failure}</p>}
      <footer><button type="button" disabled={busy} onClick={onClose}>취소</button>
        <button type="submit" className="rm-btn-primary" disabled={busy}>
          {busy ? '저장 중…' : planned ? '훈련 예정 추가' : '훈련 기록 추가'}
        </button>
      </footer>
    </form>
  </PanelDialog>
}
