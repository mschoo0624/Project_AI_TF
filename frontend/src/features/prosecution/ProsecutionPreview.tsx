import { useEffect, useRef, useState } from 'react'
import { documentTime, errorMessage, prosecutionBundleRequest } from './api'
import { fieldsEqual } from './draft'
import type { DraftFields } from './types'
import type { ProsecutionDraftState } from './useProsecutionDraft'
import useProsecutionPdf from './useProsecutionPdf'
import ProsecutionAttachments from './ProsecutionAttachments'
import templateUrl from '../../assets/[별지 6] 예비군법 위반자 고발장(예비군 조직·편성과 운영에 관한 훈령).pdf?url'

export default function ProsecutionPreview({ draft }: { draft: ProsecutionDraftState }) {
  const { form, saved, saving, generated, dirty, canSave, showTemplate } = draft
  const [previewFields, setPreviewFields] = useState<DraftFields | null>(null)
  // Capture the first ready draft once per tab entry; later edits remain manual.
  if (!previewFields && draft.canPreview && (draft.mode === 'linked' || saved)) setPreviewFields({ ...form })
  const pdf = useProsecutionPdf(previewFields ? '/prosecution-documents/preview' : null, previewFields ?? undefined)
  const autoCardRequested = useRef(false)
  const { ensureInitialFormationCard } = draft.attachments
  useEffect(() => {
    if (!saved && draft.mode === 'linked' && draft.canPreview && draft.sources && !autoCardRequested.current) {
      autoCardRequested.current = true
      void ensureInitialFormationCard(draft.personId, draft.sources.person.name).catch(() => {})
    }
  }, [saved, draft.mode, draft.canPreview, draft.sources, draft.personId, ensureInitialFormationCard])
  const [bundling, setBundling] = useState(false)
  const [bundleError, setBundleError] = useState('')
  const bundleRequest = useRef<AbortController | null>(null)
  const previewOutdated = previewFields && !fieldsEqual(form, previewFields)

  useEffect(() => () => bundleRequest.current?.abort(), [])

  const createPreview = () => {
    if (!draft.canPreview || bundling) return
    setPreviewFields({ ...form })
    setBundleError('')
    draft.showPreview()
  }

  const downloadAll = async () => {
    if (!pdf.blob || !draft.attachments.ready || !previewFields || bundleRequest.current) return
    const controller = new AbortController()
    bundleRequest.current = controller
    setBundling(true)
    setBundleError('')
    try {
      const files = await draft.attachments.blobsForBundle(controller.signal)
      const bundle = await prosecutionBundleRequest(pdf.blob, files, controller.signal)
      if (controller.signal.aborted) return
      const url = URL.createObjectURL(bundle)
      const link = document.createElement('a')
      link.href = url
      link.download = `고발장_${previewFields.number || '초안'}_${previewFields.name || '수동작성'}_첨부자료.zip`
      document.body.append(link)
      link.click()
      link.remove()
      window.setTimeout(() => URL.revokeObjectURL(url), 1000)
    } catch (cause) {
      if (!controller.signal.aborted) setBundleError(errorMessage(cause))
    } finally {
      if (!controller.signal.aborted) {
        bundleRequest.current = null
        setBundling(false)
      }
    }
  }

  return <section className="prosecution-draft-preview" aria-label="고발장 미리보기">
    <div className="prosecution-preview-toolbar">
      <div><strong>{showTemplate ? '원본 양식' : '검토용 초안'}</strong>
        {generated && <small>{dirty ? '저장하지 않은 변경사항' : saved ? '저장됨' : '작성 중'}{saved && ` · ${documentTime(saved.updated_at)}`}</small>}
        {!showTemplate && previewOutdated && <small>변경된 내용을 반영하려면 ‘작성’을 눌러 주세요.</small>}
      </div>
      <div>
        <button type="button" disabled={!draft.canPreview || pdf.loading || bundling} onClick={createPreview}>{pdf.loading ? '작성 중…' : '작성'}</button>
        <button type="button" className="prosecution-primary" disabled={!canSave || !dirty} onClick={() => void draft.save()}>{saving ? '저장 중…' : '저장'}</button>
        <button type="button" disabled={!canSave || showTemplate} onClick={() => void draft.save(true)}>{dirty ? '저장 후 인쇄' : '인쇄 미리보기'}</button>
      </div>
    </div>
    <div className="prosecution-preview-content">
      {showTemplate ? <iframe title="고발장 원본 양식" src={templateUrl} />
        : generated ? <>
          {!previewFields && <p className="prosecution-draft-empty">내용을 확인한 뒤 ‘작성’을 누르면 PDF 미리보기가 표시됩니다.</p>}
          {pdf.loading && <p role="status" className="prosecution-draft-empty">원본 양식으로 PDF 미리보기를 만드는 중…</p>}
          {pdf.error && <div role="alert" className="prosecution-pdf-error"><p>{pdf.error}</p><button type="button" disabled={!draft.canPreview} onClick={createPreview}>다시 작성</button></div>}
          {pdf.url && <iframe key={pdf.url} title="고발장 초안 PDF 미리보기" src={pdf.url} />}
        </>
          : <p className="prosecution-draft-empty">인원·훈련 정보를 불러오는 중입니다.</p>}
    </div>
    <footer className="prosecution-preview-footer">
      <ProsecutionAttachments attachments={draft.attachments} disabled={saving || draft.opening || bundling} />
      {bundleError && <p role="alert" className="prosecution-attachment-error">{bundleError}</p>}
      <div className="prosecution-download-all">
        <button type="button" className="prosecution-primary" disabled={!pdf.blob || !draft.attachments.ready || bundling}
          onClick={() => void downloadAll()}>{bundling ? '다운로드 준비 중…' : '모두 다운로드'}</button>
      </div>
    </footer>
  </section>
}
