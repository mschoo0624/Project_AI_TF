import { useState } from 'react'
import WorkspaceTabs from '../../components/WorkspaceTabs'
import ProsecutionRoster from './ProsecutionRoster'
import ProsecutionDraft from './ProsecutionDraft'
import ProsecutionSavedDocuments from './ProsecutionSavedDocuments'
import useProsecutionDraft from './useProsecutionDraft'
import { useProsecutionQuery } from './useProsecutionQuery'
import type { ProsecutionTarget, SavedDocumentSummary } from './types'
import './prosecution.css'

export default function ProsecutionPage({ revision, active = true }: { revision: number; active?: boolean }) {
  const [tab, setTab] = useState<'targets' | 'draft' | 'saved'>('targets')
  const [savedFocus, setSavedFocus] = useState('')
  const [savedRevision, setSavedRevision] = useState(0)
  const targetsQuery = useProsecutionQuery<ProsecutionTarget[]>('/reservists/prosecution-targets', revision, active)
  const savedDocumentsQuery = useProsecutionQuery<SavedDocumentSummary[]>('/prosecution-documents', revision + savedRevision, active && tab === 'targets')
  const draft = useProsecutionDraft(revision, active)
  const openDraft = (personId: string) => {
    if (draft.selectPerson(personId)) setTab('draft')
  }

  return <div className="review-management rm-prosecution-management">
    <WorkspaceTabs<'targets' | 'draft' | 'saved'> label="고발 검토 대상 메뉴" value={tab} onChange={setTab}
      items={[{ id: 'targets', label: '고발 검토 대상 목록' }, { id: 'draft', label: '고발장 작성' }, { id: 'saved', label: '저장된 고발장' }]} />
    <div className="review-main-content rm-prosecution-content review-roster-content" hidden={tab !== 'targets'}>
      <ProsecutionRoster revision={revision} active={active} targetsQuery={targetsQuery} savedDocumentsQuery={savedDocumentsQuery}
        onWrite={openDraft} writingDisabled={draft.saving} />
    </div>
    <div className="review-main-content rm-prosecution-content" hidden={tab !== 'draft'}>
      <ProsecutionDraft draft={draft} active={active && tab === 'draft'} onShowTargets={() => setTab('targets')}
        onSaved={id => { setSavedFocus(id); setSavedRevision(value => value + 1); setTab('saved') }} />
    </div>
    <div className="review-main-content rm-prosecution-content" hidden={tab !== 'saved'}>
      <ProsecutionSavedDocuments active={active && tab === 'saved'} revision={revision + savedRevision} focusId={savedFocus}
        onDeleted={savedDocumentsQuery.reload} />
    </div>
  </div>
}
