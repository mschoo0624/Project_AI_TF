import type { Check, Submission } from './classifierApi'

const present = (value: unknown) => value != null && String(value).trim() !== ''
const invalidMessage = '생년월일과 주민등록번호상 날짜가 불일치하거나 근거가 유효하지 않습니다. 원본을 확인하세요.'

function calendar(year: number, month: number, day: number): string | null {
  const date = new Date(Date.UTC(year, month - 1, day))
  return date.getUTCFullYear() === year && date.getUTCMonth() === month - 1 && date.getUTCDate() === day
    ? `${String(year).padStart(4, '0')}-${String(month).padStart(2, '0')}-${String(day).padStart(2, '0')}` : null
}

function birthDate(value: unknown, resident = false): string | null {
  const text = String(value ?? '').trim()
  const complete = /^(\d{4})\s*(?:[-./]|년)\s*(\d{1,2})\s*(?:[-./]|월)\s*(\d{1,2})\s*(?:[.]|일)?$/.exec(text)
  if (complete) return calendar(Number(complete[1]), Number(complete[2]), Number(complete[3]))
  if (!resident) return null
  const number = /^(\d{2})(\d{2})(\d{2})(?:-?([0-9*xX●•○ㅇ?＿_＊]{1,7}))?$/.exec(text.replace(/\s/g, ''))
  if (!number) return null
  const century = ({ '1': 1900, '2': 1900, '3': 2000, '4': 2000, '5': 1900, '6': 1900, '7': 2000, '8': 2000, '9': 1800, '0': 1800 } as Record<string, number>)[number[4]?.[0]]
  const parsed = calendar((century ?? 2000) + Number(number[1]), Number(number[2]), Number(number[3]))
  return parsed && century == null ? `??${parsed.slice(2)}` : parsed
}

/** Correct old date-shaped resident-number warnings without changing stored AI results. */
export function birthReviewMessage(item: Submission, check?: Check): string | null {
  const direct = item.extraction.fields.subject_birth_date
  const resident = item.extraction.fields.patient_resident_number
  const fields = [direct, resident].filter(field => present(field?.value))
  if (!fields.length) return '본인확인 정보가 부족합니다. 생년월일 또는 주민등록번호를 원본에서 확인하세요.'
  const dates = [present(direct?.value) ? birthDate(direct.value) : undefined,
    present(resident?.value) ? birthDate(resident.value, true) : undefined].filter(value => value !== undefined)
  if (fields.some(field => ['invalid', 'conflicting', 'unresolved'].includes(field.status) || field.errors?.length)
      || dates.some(value => value === null)) return check?.message || invalidMessage
  if (dates.length === 2) {
    const [left, right] = dates as string[]
    return (left.startsWith('??') || right.startsWith('??') ? left.slice(2) === right.slice(2) : left === right)
      ? null : invalidMessage
  }
  return check?.status === 'review' ? check.message || invalidMessage : null
}
