import { useEffect, useRef, useState } from 'react'
import { documentTime } from './api'
import { fieldsEqual } from './draft'
import type { DraftFields } from './types'
import type { ProsecutionDraftState } from './useProsecutionDraft'
import useProsecutionPdf from './useProsecutionPdf'
import ProsecutionAttachments from './ProsecutionAttachments'
import templateUrl from '../../assets/[별지 6] 예비군법 위반자 고발장(예비군 조직·편성과 운영에 관한 훈령).pdf?url'

export default function ProsecutionPreview({ draft, onSaved, onCancel }: {
  draft: ProsecutionDraftState; onSaved: (id: string) => void; onCancel: () => void
}) {
  const { form, saved, saving, generated, dirty, canSave, showTemplate } = draft
  const [previewFields, setPreviewFields] = useState<DraftFields | null>(null)
  // Capture the first ready draft once per tab entry; later edits remain manual.
  if (!saved && !previewFields && draft.canPreview && draft.mode === 'linked') setPreviewFields({ ...form })
  const pdf = useProsecutionPdf(saved ? `/prosecution-documents/${encodeURIComponent(saved.id)}/pdf`
    : previewFields ? '/prosecution-documents/preview' : null, saved ? undefined : previewFields ?? undefined)
  const autoCardRequested = useRef(false)
  const { ensureInitialFormationCard } = draft.attachments
  useEffect(() => {
    if (!saved && draft.mode === 'linked' && draft.canPreview && draft.sources && !autoCardRequested.current) {
      autoCardRequested.current = true
      void ensureInitialFormationCard(draft.personId, draft.sources.person.name).catch(() => {})
    }
  }, [saved, draft.mode, draft.canPreview, draft.sources, draft.personId, ensureInitialFormationCard])
  const previewOutdated = !saved && previewFields && !fieldsEqual(form, previewFields)

  const createPreview = () => {
    if (!draft.canPreview || saved) return
    setPreviewFields({ ...form })
    draft.showPreview()
  }

  return <section className="prosecution-draft-preview" aria-label="고발장 미리보기">
    <div className="prosecution-preview-toolbar">
      <div><strong>{showTemplate ? '원본 양식' : '고발장 미리보기'}</strong>
        {generated && <small>{dirty ? '저장하지 않은 변경사항' : saved ? '저장됨' : '작성 중'}{saved && ` · ${documentTime(saved.updated_at)}`}</small>}
        {!showTemplate && previewOutdated && <small>변경된 내용을 반영하려면 ‘작성’을 눌러 주세요.</small>}
      </div>
      <div>
        <button type="button" className="prosecution-primary" disabled={!draft.canPreview || pdf.loading || Boolean(saved)} onClick={createPreview}>{pdf.loading && !saved ? '작성 중…' : '작성'}</button>
        <button type="button" disabled={saving || draft.opening} onClick={onCancel}>작성 취소</button>
      </div>
    </div>
    <div className="prosecution-preview-content">
      {showTemplate ? <iframe title="고발장 원본 양식" src={templateUrl} />
        : generated ? <>
          {!saved && !previewFields && <p className="prosecution-draft-empty">내용을 확인한 뒤 ‘작성’을 누르면 PDF 미리보기가 표시됩니다.</p>}
          {pdf.loading && <p role="status" className="prosecution-draft-empty">{saved ? '저장된 고발장 PDF를 불러오는 중…' : '원본 양식으로 PDF 미리보기를 만드는 중…'}</p>}
          {pdf.error && <div role="alert" className="prosecution-pdf-error"><p>{pdf.error}</p><button type="button" disabled={saved ? pdf.loading : !draft.canPreview}
            onClick={saved ? pdf.reload : createPreview}>{saved ? '다시 불러오기' : '다시 작성'}</button></div>}
          {pdf.url && <iframe key={pdf.url} title={saved ? '저장된 고발장 PDF' : '고발장 초안 PDF 미리보기'} src={pdf.url} />}
        </>
          : <p className="prosecution-draft-empty">인원·훈련 정보를 불러오는 중입니다.</p>}
    </div>
    <footer className="prosecution-preview-footer">
      <ProsecutionAttachments attachments={draft.attachments} disabled={saving || draft.opening} readOnly={Boolean(saved && !dirty)} />
      <div className="prosecution-download-all">
        {saved && !dirty ? <button type="button" className="prosecution-primary" onClick={() => onSaved(saved.id)}>저장된 고발장 보기</button>
          : <button type="button" className="prosecution-primary" disabled={!canSave || !dirty || (!saved && (!pdf.blob || Boolean(previewOutdated)))}
            onClick={() => void draft.save().then(document => { if (document) onSaved(document.id) })}>{saving ? '저장 중…' : '저장'}</button>}
      </div>
    </footer>
  </section>
}
