import { useState } from 'react'
import WorkspaceTabs from '../../components/WorkspaceTabs'
import ProsecutionRoster from './ProsecutionRoster'
import ProsecutionDraft from './ProsecutionDraft'
import useProsecutionDraft from './useProsecutionDraft'
import { useProsecutionQuery } from './useProsecutionQuery'
import type { ProsecutionTarget } from './types'
import './prosecution.css'

export default function ProsecutionPage({ revision, active = true }: { revision: number; active?: boolean }) {
  const [tab, setTab] = useState<'targets' | 'draft'>('targets')
  const targetsQuery = useProsecutionQuery<ProsecutionTarget[]>('/reservists/prosecution-targets', revision, active)
  const draft = useProsecutionDraft(revision, active)
  const openDraft = (personId: string) => {
    if (draft.selectPerson(personId)) setTab('draft')
  }

  return <div className="review-management rm-prosecution-management">
    <WorkspaceTabs<'targets' | 'draft'> label="고발 검토 대상 메뉴" value={tab} onChange={setTab}
      items={[{ id: 'targets', label: '고발 검토 대상 목록' }, { id: 'draft', label: '고발장 작성' }]} />
    <div className="review-main-content rm-prosecution-content review-roster-content" hidden={tab !== 'targets'}>
      <ProsecutionRoster revision={revision} active={active} targetsQuery={targetsQuery} onWrite={openDraft} writingDisabled={draft.saving} />
    </div>
    <div className="review-main-content rm-prosecution-content" hidden={tab !== 'draft'}>
      <ProsecutionDraft draft={draft} active={active && tab === 'draft'} onShowTargets={() => setTab('targets')} />
    </div>
  </div>
}
