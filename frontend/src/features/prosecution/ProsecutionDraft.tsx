import { documentTime } from './api'
import { fieldGroups, fieldMaxLength, formatTraining, isLinkedField, textFields } from './draft'
import type { ProsecutionDraftState } from './useProsecutionDraft'
import ProsecutionSavedDocuments from './ProsecutionSavedDocuments'
import ProsecutionPrintDialog from './ProsecutionPrintDialog'
import ProsecutionPreview from './ProsecutionPreview'
import './prosecution.css'

export default function ProsecutionDraft({ draft, active, onShowTargets }: { draft: ProsecutionDraftState; active: boolean; onShowTargets: () => void }) {
  const { form, saved, sources, saving, loading, generated, showTemplate, printDocument } = draft

  return <main className="prosecution-draft">
    <header>
      <div><h1>고발장 작성</h1><p>직접 내용을 작성하거나 고발대상자 목록에서 인원·훈련 정보를 불러올 수 있습니다.</p></div>
      <div className="prosecution-header-actions">
        <button type="button" disabled={saving || draft.opening} onClick={draft.newManual}>새로 작성</button>
        <button type="button" disabled={saving} onClick={() => draft.setSavedListOpen(true)}>저장된 고발장</button>
        <button type="button" onClick={draft.toggleTemplate}>{showTemplate ? '작성 미리보기' : '원본 양식 보기'}</button>
      </div>
    </header>
    {draft.detailError && <div role="alert" className="rm-org-error">
      <p>{draft.detailError}</p>
      <button type="button" disabled={loading} onClick={draft.reload}>다시 불러오기</button>
    </div>}
    {draft.saveError && <p role="alert" className="rm-org-error">{draft.saveError}</p>}
    {draft.limitError && <p role="alert" className="rm-org-error">{draft.limitError}</p>}
    {draft.notice && <p role="status" className="prosecution-save-notice">{draft.notice}</p>}
    <div className="prosecution-draft-layout">
      <section className="prosecution-draft-editor" aria-label="고발장 입력">
        <div className="prosecution-editor-actions"><button type="button" disabled={saving || draft.opening} onClick={onShowTargets}>고발대상자 목록</button></div>
        {!saved && loading && <p role="status">{draft.mode === 'manual' ? '문서 공통 정보를 불러오는 중…' : '선택한 대상자의 인원·훈련 정보를 불러오는 중…'}</p>}
        {sources && !saved && <>
          <p>{sources.reasons.join(' / ') || '현재 고발 검토 대상으로 분류되지 않은 인원입니다.'}</p>
          <fieldset><legend>초안에 포함할 훈련</legend>
            {!sources.records.length && <p>자동 작성에 사용할 확정된 과거 무단불참 기록이 없습니다.</p>}
            {sources.records.map(record => <label className="prosecution-training-choice" key={record.id}>
              <input type="checkbox" disabled={saving || loading} checked={draft.selected.includes(record.id)}
                onChange={event => draft.toggleTraining(record.id, event.target.checked)} />
              <span>{formatTraining(record)}<small>{record.schedule_title && `${record.schedule_title} · `}확정자: {record.confirmed_by}</small></span>
            </label>)}
          </fieldset>
          {!draft.selected.length && sources.records.length > 0 && <p>저장할 고발장에 포함할 훈련을 하나 이상 선택하세요.</p>}
        </>}
        {saved && draft.draftRecords.length > 0 && <fieldset>
          <legend>저장된 작성 근거 · {saved.fields.name}</legend><p>{saved.fields.military_number}</p>
          {draft.draftRecords.map(record => <p key={record.id}>{formatTraining(record)}</p>)}
          <p>저장 당시 선택한 훈련입니다.</p>
        </fieldset>}
        {fieldGroups.map(group => <fieldset key={group.title} disabled={!generated || saving || draft.opening || (draft.mode === 'linked' && !saved && loading)}>
          <legend>{group.title}</legend>
          <div className="prosecution-fields">{group.fields.map(([key, label]) => <label key={key}>{label}
            <input value={form[key] ?? ''} readOnly={isLinkedField(key, draft.mode === 'manual')} maxLength={fieldMaxLength(key)}
              inputMode={key === 'birth_digits' ? 'numeric' : undefined}
              onChange={event => draft.changeField(key, event.target.value)} />
            {key === 'number' && generated && !saved && <small className="prosecution-field-hint">연도별 순번 · 저장 시 확정</small>}
          </label>)}</div>
        </fieldset>)}
        {textFields.map(([key, label]) => <label key={key}>{label}
          <textarea disabled={!generated || saving || draft.opening || (draft.mode === 'linked' && !saved && loading)} rows={5} maxLength={fieldMaxLength(key)} value={form[key]}
            onChange={event => draft.changeField(key, event.target.value)} />
        </label>)}
        <fieldset disabled={!generated || saving || draft.opening || (draft.mode === 'linked' && !saved && loading)}>
          <legend>7. 관련 사건의 초범 또는 재범 여부</legend>
          <div className="prosecution-repeat-options">
            {[['first', '초범'], ['repeat', '재범']].map(([value, label]) => <label className="prosecution-confirmation-choice" key={value}>
              <input type="radio" name="prosecution-repeat" checked={form.repeat === value} onChange={() => draft.changeField('repeat', value)} />{label}
            </label>)}
          </div>
          <p className="prosecution-field-hint">{form.repeat_source === 'manual' ? '담당자 선택' : '저장된 고발장 이력에 따른 추천'} · 실제 사건 이력을 확인하여 수정할 수 있습니다.</p>
          <label>비고<textarea rows={2} maxLength={fieldMaxLength('repeat_note')} value={form.repeat_note ?? ''}
            onChange={event => draft.changeField('repeat_note', event.target.value)} /></label>
        </fieldset>
        <p>원본 양식의 모든 항목을 확인하세요. 정보가 없는 항목은 출력물에서 빈칸으로 남습니다. 서명·관인은 자동 생성하지 않습니다.</p>
      </section>
      {active && <ProsecutionPreview key={draft.previewSession} draft={draft} />}
    </div>
    {draft.savedListOpen && <ProsecutionSavedDocuments onClose={() => draft.setSavedListOpen(false)} onOpen={draft.openSaved} onPrint={draft.printSaved} />}
    {printDocument && <ProsecutionPrintDialog key={`${printDocument.id}:${printDocument.version}`} documentId={printDocument.id}
      documentNumber={printDocument.fields.number} title={printDocument.fields.name || printDocument.fields.military_number || '수동 작성'}
      savedAt={documentTime(printDocument.updated_at)} onClose={draft.closePrint} />}
  </main>
}
