import { useState } from 'react'
import { shortDate, thisMonthKey, todayKey } from './dates'
import { currentUserName, unitPermissions } from './permissions'
import FormPreview from './FormPreview'
import { UnitModal, UnitPage } from './UnitLayout'
import { nextId, useForms } from './unitStore'
import type { FormCategory, FormDocument } from './types'
import './FormLibraryPage.css'

const categories: FormCategory[] = ['보고', '훈련', '점검', '행정']
const tabs: ('전체' | FormCategory)[] = ['전체', ...categories]
// 브라우저 저장 용량 때문에 둔 제한입니다. 백엔드 업로드로 바꾸면 없앱니다.
const MAX_FILE_BYTES = 1024 * 1024
type Draft = { id: number | null; category: FormCategory; title: string; file: File | null }

const readAsDataUrl = (file: File) => new Promise<string>((resolve, reject) => {
  const reader = new FileReader()
  reader.onload = () => resolve(String(reader.result))
  reader.onerror = () => reject(reader.error)
  reader.readAsDataURL(file)
})

function download(item: FormDocument) {
  const link = document.createElement('a')
  const url = item.fileData ?? URL.createObjectURL(new Blob([`${item.title}\n\n예시 양식입니다. 실제 파일은 업로드해 주세요.\n`], { type: 'text/plain;charset=utf-8' }))
  link.href = url
  link.download = item.fileName
  link.click()
  if (!item.fileData) window.setTimeout(() => URL.revokeObjectURL(url), 0)
}

export default function FormLibraryPage() {
  const can = unitPermissions()
  const [forms, saveForms] = useForms()
  const [tab, setTab] = useState<typeof tabs[number]>('전체')
  const [draft, setDraft] = useState<Draft | null>(null)
  const [previewing, setPreviewing] = useState<FormDocument | null>(null)
  const [error, setError] = useState('')
  const [saving, setSaving] = useState(false)

  const shown = forms.filter(item => tab === '전체' || item.category === tab).sort((a, b) => b.id - a.id)
  const close = () => { setDraft(null); setError('') }

  const submit = async () => {
    if (!draft || !can.formUpload || saving) return
    const title = draft.title.trim()
    if (!title) { setError('양식명을 입력해 주세요.'); return }
    if (draft.id === null && !draft.file) { setError('파일을 선택해 주세요.'); return }
    if (draft.file && draft.file.size > MAX_FILE_BYTES) { setError('지금은 1MB 이하 파일만 올릴 수 있습니다.'); return }
    setSaving(true)
    try {
      const file = draft.file ? { fileName: draft.file.name, fileData: await readAsDataUrl(draft.file) } : null
      const saved = saveForms(current => draft.id === null
        ? [...current, { id: nextId(current), category: draft.category, title, author: currentUserName(), date: todayKey(), fileName: '', ...file }]
        : current.map(item => item.id === draft.id ? { ...item, category: draft.category, title, ...file } : item))
      if (saved) { setTab('전체'); close() }
      else setError('저장 공간이 부족해 저장하지 못했습니다.')
    } catch {
      setError('파일을 읽지 못했습니다.')
    } finally {
      setSaving(false)
    }
  }

  return <UnitPage title="양식 자료실"
    action={can.formUpload && <button type="button" className="rm-btn rm-btn-primary" onClick={() => setDraft({ id: null, category: '보고', title: '', file: null })}>업로드</button>}
    cards={[
      { label: '등록 양식 수', value: forms.length, detail: '전체 분류', icon: '▤', tone: 'blue' },
      { label: '이번 달 추가', value: forms.filter(item => item.date.startsWith(thisMonthKey())).length, detail: '이번 달 등록', icon: '+', tone: 'green' },
      ...categories.slice(0, 2).map(category => ({ label: `${category} 양식`, value: forms.filter(item => item.category === category).length, detail: `${category} 분류`, icon: '●', tone: 'orange' as const })),
    ]}>
    <nav className="rm-transfer-filters" aria-label="양식 분류">
      {tabs.map(item => <button type="button" key={item} className={tab === item ? 'is-active' : ''} onClick={() => setTab(item)}>{item}</button>)}
    </nav>

    {/* 공지사항 팝업의 게시판 스타일(App.css의 home-notice-table*)을 재사용합니다. */}
    <section className="unit-card unit-board" aria-label="양식 게시판">
      <div className="home-notice-table-head"><span>번호</span><span>분류</span><span>양식명</span><span>등록자</span><span>등록일</span><span>미리보기</span><span>다운로드</span></div>
      <ul className="home-notice-table">
        {shown.map(item => <li key={item.id}>
          <div className="home-notice-table-row">
            <span>{item.id}</span>
            <span>{item.category}</span>
            <span className="home-notice-table-title">{can.formUpload
              ? <button type="button" className="unit-link" title="양식 수정" onClick={() => setDraft({ id: item.id, category: item.category, title: item.title, file: null })}>{item.title}</button>
              : item.title}</span>
            <span>{item.author}</span>
            <span>{shortDate(item.date)}</span>
            <span><button type="button" className="unit-download" aria-label={`${item.title} 미리보기`} onClick={() => setPreviewing(item)}>미리보기</button></span>
            <span><button type="button" className="unit-download" aria-label={`${item.title} 다운로드`} onClick={() => download(item)}>다운로드</button></span>
          </div>
        </li>)}
      </ul>
      {shown.length === 0 && <p className="unit-empty">등록된 양식이 없습니다.</p>}
    </section>

    {previewing && <FormPreview item={previewing} onClose={() => setPreviewing(null)} onDownload={() => download(previewing)} />}

    {draft && <UnitModal title={draft.id === null ? '양식 업로드' : '양식 수정'} onClose={close} onSubmit={() => void submit()} submitLabel={saving ? '저장 중…' : '저장'} error={error}>
      <div className="rm-create-person-grid">
        <label>분류<select value={draft.category} onChange={e => setDraft({ ...draft, category: e.target.value as FormCategory })}>{categories.map(c => <option key={c}>{c}</option>)}</select></label>
        <label>양식명<input required autoFocus value={draft.title} onChange={e => setDraft({ ...draft, title: e.target.value })} /></label>
        <label className="wide">파일{draft.id !== null && ' (바꿀 때만 선택)'}<input type="file" required={draft.id === null} onChange={e => setDraft({ ...draft, file: e.target.files?.[0] ?? null })} /><small>1MB 이하. 지금은 이 브라우저에만 저장됩니다.</small></label>
      </div>
    </UnitModal>}
  </UnitPage>
}
