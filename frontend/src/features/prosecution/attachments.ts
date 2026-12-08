export type AttachmentKind = 'formation_card' | 'manual'

export type SavedAttachment = {
  id: string
  filename: string
  content_type: string
  size: number
  kind: AttachmentKind
}

export type ProsecutionAttachment = SavedAttachment & {
  persistedId?: string
  blob?: Blob
  personId?: string
}

export type AttachmentSaveResult = { attachments: SavedAttachment[]; version: number }
export type AttachmentDownload = { filename: string; blob: Blob }

export const MAX_ATTACHMENTS = 20
export const MAX_ATTACHMENT_SIZE = 10 * 1024 * 1024
export const MAX_ATTACHMENTS_SIZE = 50 * 1024 * 1024

export function attachmentFilename(value: string): string {
  const basename = value.split(/[\\/]/).pop() ?? ''
  const name = Array.from(basename).map(character => character.charCodeAt(0) < 32 || character.charCodeAt(0) === 127 || '<>:"|?*'.includes(character) ? '_' : character).join('').replace(/^[ .]+|[ .]+$/g, '')
  if (!name) return '첨부자료'
  const characters = Array.from(name)
  if (characters.length <= 200) return name
  const dot = name.lastIndexOf('.')
  const suffix = dot >= 0 && Array.from(name.slice(dot + 1)).length <= 20 ? name.slice(dot) : ''
  return characters.slice(0, 200 - Array.from(suffix).length).join('') + suffix
}

export function attachmentLimitError(existing: { size: number }[], additions: { size: number; filename: string }[]): string {
  if (existing.length + additions.length > MAX_ATTACHMENTS) return `증거자료는 최대 ${MAX_ATTACHMENTS}개까지 첨부할 수 있습니다.`
  const empty = additions.find(item => !item.size)
  if (empty) return `‘${empty.filename}’ 파일이 비어 있습니다.`
  const large = additions.find(item => item.size > MAX_ATTACHMENT_SIZE)
  if (large) return `‘${large.filename}’ 파일이 10 MiB를 초과합니다.`
  if ([...existing, ...additions].reduce((sum, item) => sum + item.size, 0) > MAX_ATTACHMENTS_SIZE) return '증거자료의 전체 크기는 50 MiB를 초과할 수 없습니다.'
  return ''
}

export function attachmentSignature(items: ProsecutionAttachment[]): string {
  return JSON.stringify(items.map(item => item.persistedId ?? item.id))
}

export function attachmentSaveBody(items: ProsecutionAttachment[], version: number): FormData {
  const body = new FormData()
  const additions = items.filter(item => !item.persistedId)
  body.append('version', String(version))
  body.append('keep_ids', JSON.stringify(items.flatMap(item => item.persistedId ? [item.persistedId] : [])))
  body.append('kinds', JSON.stringify(additions.map(item => item.kind)))
  for (const item of additions) {
    if (!item.blob) throw new Error(`‘${item.filename}’ 파일을 찾을 수 없습니다. 파일을 다시 첨부하세요.`)
    body.append('files', item.blob, item.filename)
  }
  return body
}

// Preserve the browser's original bytes and row identity after the server assigns IDs.
export function reconcileAttachments(items: ProsecutionAttachment[], saved: SavedAttachment[]): ProsecutionAttachment[] {
  const unmatched = [...saved]
  const retainedIds = new Set(items.flatMap(item => item.persistedId ? [item.persistedId] : []))
  const reconciled = items.map(item => {
    const index = unmatched.findIndex(candidate => item.persistedId
      ? candidate.id === item.persistedId
      : !retainedIds.has(candidate.id) && candidate.filename === item.filename && candidate.kind === item.kind && candidate.size === item.size)
    if (index < 0) throw new Error('저장된 증거자료 목록이 일치하지 않습니다. 다시 불러와 확인하세요.')
    const [metadata] = unmatched.splice(index, 1)
    return { ...item, ...metadata, id: item.id, persistedId: metadata.id }
  })
  if (unmatched.length) throw new Error('저장된 증거자료 목록이 일치하지 않습니다. 다시 불러와 확인하세요.')
  return reconciled
}
