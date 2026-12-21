import { useEffect, useState } from 'react'
import './ResourceManagement.css'
import ReviewManagement from '../review/ReviewManagement'
import ResourceRosterPage from './ResourceRosterPage'
import OrganizationPage from './OrganizationPage'
import TransferIntakePage from './TransferIntakePage'
import ProsecutionPage from '../prosecution/ProsecutionPage'
import TravelManagementPage from './TravelManagementPage'
import { resourceTabs } from './resourceTabs'
import type { ResourceTabId } from './resourceTabs'
import type { PersonDetailTab, RosterRoute } from './rosterNavigation'

type RosterSubTabId = 'people' | 'transfers'

export type CopilotView = {
  key: number
  subtab: RosterSubTabId
  filter: { label: string; ids: string[] } | null
  highlight: string[]
}

export default function ResourceManagement(
  { initialTab = 'organization', selectedTab, onTabChange, copilotView = null, dataRevision = 0, onClearCopilotFilter, onOpenTrainingEvent, detailRoute = null, onPersonDetailNavigate }: {
    initialTab?: ResourceTabId
    selectedTab?: ResourceTabId
    onTabChange?: (tab: ResourceTabId) => void
    copilotView?: CopilotView | null
    dataRevision?: number
    onClearCopilotFilter?: () => void
    onOpenTrainingEvent?: (scheduleId: number) => void
    detailRoute?: RosterRoute | null
    onPersonDetailNavigate?: (person: string | null, tab: PersonDetailTab, replace?: boolean) => void
  } = {},
) {
  const [localTab, setLocalTab] = useState<ResourceTabId>(initialTab)
  const activeTab = selectedTab ?? localTab
  const setActiveTab = (tab: ResourceTabId) => { setLocalTab(tab); onTabChange?.(tab) }
  const [rosterSubTab, setRosterSubTab] = useState<RosterSubTabId>('people')
  const [localRevision, setRevision] = useState(0)
  const [pendingTransfers, setPendingTransfers] = useState(0)
  const revision = localRevision + dataRevision
  const copilotKey = copilotView?.key
  const copilotSubtab = copilotView?.subtab

  const [seenCopilotKey, setSeenCopilotKey] = useState(copilotKey)
  if (copilotKey !== seenCopilotKey) {
    setSeenCopilotKey(copilotKey)
    if (copilotSubtab) setRosterSubTab(copilotSubtab)
  }
  const [seenDetailRoute, setSeenDetailRoute] = useState(detailRoute)
  if (detailRoute !== seenDetailRoute) {
    setSeenDetailRoute(detailRoute)
    if (detailRoute?.person) setRosterSubTab('people')
  }

  const refreshResourceData = () => setRevision(value => value + 1)

  useEffect(() => {
    const refresh = () => setRevision(value => value + 1)
    window.addEventListener('review-data-changed', refresh)
    return () => window.removeEventListener('review-data-changed', refresh)
  }, [])

  return <section className={`rm-shell${activeTab === 'organization' ? ' rm-shell--organization' : ''}`} aria-label="자원관리">
    <nav className="rm-top-tabs" aria-label="자원관리 하위 메뉴">
      {resourceTabs.map(tab => <button
        key={tab.id}
        type="button"
        aria-label={`${tab.label} 화면 열기`}
        className={`rm-top-tab ${activeTab === tab.id ? 'is-active' : ''}`}
        aria-current={activeTab === tab.id ? 'page' : undefined}
        onClick={() => setActiveTab(tab.id)}
      >
        {tab.label}
      </button>)}
    </nav>

    <div className="rm-tab-pane" hidden={activeTab !== 'roster'}>
      <div className="rm-roster-tab-container">
        <nav className="rm-roster-subtabs" aria-label="편성인원목록 메뉴">
          <button type="button" className={rosterSubTab === 'people' ? 'is-active' : ''}
            aria-current={rosterSubTab === 'people' ? 'page' : undefined} onClick={() => setRosterSubTab('people')}>편성인원목록</button>
          <button type="button" className={rosterSubTab === 'transfers' ? 'is-active' : ''}
            aria-current={rosterSubTab === 'transfers' ? 'page' : undefined} onClick={() => {
              setRosterSubTab('transfers')
              if (detailRoute?.person) onPersonDetailNavigate?.(null, 'training')
            }}>
            전입자{pendingTransfers > 0 && <span className="rm-transfer-tab-count" aria-label={`확인 대기 ${pendingTransfers}명`}>
              {pendingTransfers > 99 ? '99+' : pendingTransfers}
            </span>}
          </button>
        </nav>
        <div className="rm-roster-subtab-pane" hidden={rosterSubTab !== 'people'}>
          <ResourceRosterPage active={activeTab === 'roster' && rosterSubTab === 'people'} revision={revision} onDataChanged={refreshResourceData}
            linkedPersonId={detailRoute?.person ?? null} linkedDetailTab={detailRoute?.tab ?? 'training'}
            onPersonDetailNavigate={onPersonDetailNavigate}
            copilotFilter={copilotView?.filter ?? null} onClearCopilotFilter={onClearCopilotFilter}
            onOpenTrainingEvent={onOpenTrainingEvent} />
        </div>
        <div className="rm-roster-subtab-pane" hidden={rosterSubTab !== 'transfers'}>
          <TransferIntakePage active={activeTab === 'roster' && rosterSubTab === 'transfers'} badgeActive={activeTab === 'roster'}
            revision={revision} onDataChanged={refreshResourceData} onPendingCountChange={setPendingTransfers}
            highlightIds={copilotView?.highlight ?? []} />
        </div>
      </div>
    </div>
    <div className="rm-tab-pane" hidden={activeTab !== 'organization'}>
      <OrganizationPage active={activeTab === 'organization'} revision={revision} onDataChanged={refreshResourceData} onOpenTrainingEvent={onOpenTrainingEvent} />
    </div>
    <div className="rm-tab-pane" hidden={activeTab !== 'hold'}>
      <ReviewManagement active={activeTab === 'hold'} />
    </div>
    <div className="rm-tab-pane" hidden={activeTab !== 'travel'}><TravelManagementPage active={activeTab === 'travel'} revision={revision} onDataChanged={refreshResourceData} /></div>
    <div id="resource-prosecution" className="rm-tab-pane" hidden={activeTab !== 'prosecution'}>
      <ProsecutionPage revision={revision} active={activeTab === 'prosecution'} />
    </div>
  </section>
}
