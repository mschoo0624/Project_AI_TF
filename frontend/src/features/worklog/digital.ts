import type { WorkLogDetail, WorkLogDigital, WorkLogSectionKey } from './api'

export type WorkLogEditor = { detail: WorkLogDetail; digital: WorkLogDigital; notes: string; remote: WorkLogDetail | null }

export const digitalEqual = (left: WorkLogDigital, right: WorkLogDigital) => left === right || JSON.stringify(left) === JSON.stringify(right)
export const editorDirty = (editor: WorkLogEditor | null) => Boolean(editor && (editor.notes !== editor.detail.notes || !digitalEqual(editor.digital, editor.detail.digital)))
export const editorFrom = (detail: WorkLogDetail): WorkLogEditor => ({ detail, digital: detail.digital, notes: detail.notes, remote: null })
export const sameVersion = (left: WorkLogDetail, right: WorkLogDetail) => left.date === right.date && left.version === right.version
  && left.last_event_id === right.last_event_id && left.status === right.status

export function receiveWorkLog(current: WorkLogEditor | null, incoming: WorkLogDetail): WorkLogEditor {
  if (!current || current.detail.date !== incoming.date || !editorDirty(current)) return editorFrom(incoming)
  return { ...current, detail: { ...current.detail, permissions: incoming.permissions }, remote: sameVersion(current.detail, incoming) ? null : incoming }
}

export function updateDigitalRow(digital: WorkLogDigital, key: WorkLogSectionKey, id: string, field: 'item' | 'content', value: string): WorkLogDigital {
  return { ...digital, sections: digital.sections.map(section => section.key === key
    ? { ...section, rows: section.rows.map(row => row.id === id ? { ...row, [field]: value } : row) } : section) }
}

export function addDigitalRow(digital: WorkLogDigital, key: WorkLogSectionKey, id: string): WorkLogDigital {
  return { ...digital, sections: digital.sections.map(section => section.key === key && section.rows.length < 300
    ? { ...section, rows: [...section.rows, { id, item: '', content: '' }] } : section) }
}

export function removeDigitalRow(digital: WorkLogDigital, key: WorkLogSectionKey, id: string): WorkLogDigital {
  return { ...digital, sections: digital.sections.map(section => section.key === key
    ? { ...section, rows: section.rows.filter(row => row.id !== id) } : section) }
}

export function digitalSizeError(digital: WorkLogDigital | null): string {
  if (!digital) return ''
  if (digital.sections.some(section => section.rows.length > 300)) return '한 항목에는 최대 300행까지 작성할 수 있습니다.'
  if (digital.sections.some(section => section.rows.some(row => row.item.length > 200 || row.content.length > 6000))) return '항목은 200자, 내용은 6,000자 이내로 작성하세요.'
  return new TextEncoder().encode(JSON.stringify(digital)).byteLength > 500 * 1024 ? '디지털 업무일지의 전체 내용은 500 KiB 이내로 작성하세요.' : ''
}
