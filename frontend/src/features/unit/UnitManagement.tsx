import { useState } from 'react'
import type { ReactNode } from 'react'
import '../resource/ResourceManagement.css'
import './UnitManagement.css'
import EquipmentPage from './EquipmentPage'
import FormLibraryPage from './FormLibraryPage'
import InspectionPage from './InspectionPage'
import UnitSchedulePage from './UnitSchedulePage'
import { UnitPage } from './UnitLayout'
import { unitTabs } from './unitTabs'
import type { UnitTabId } from './unitTabs'

export default function UnitManagement({ selectedTab, onTabChange, forecast, onOpenTraining }: {
  selectedTab?: UnitTabId
  onTabChange?: (tab: UnitTabId) => void
  /** 예비군 정원 그래프. 그래프 코드는 App.tsx에 그대로 두고 받아서 표시합니다. */
  forecast?: ReactNode
  /** 교육훈련의 해당 훈련일정으로 이동 */
  onOpenTraining?: (scheduleId: number) => void
}) {
  const [localTab, setLocalTab] = useState<UnitTabId>('schedule')
  const activeTab = selectedTab ?? localTab
  const setActiveTab = (tab: UnitTabId) => { setLocalTab(tab); onTabChange?.(tab) }

  return <section className="rm-shell" aria-label="부대관리">
    <nav className="rm-top-tabs" aria-label="부대관리 하위 메뉴">
      {unitTabs.map(tab => <button key={tab.id} type="button"
        className={`rm-top-tab ${activeTab === tab.id ? 'is-active' : ''}`}
        aria-current={activeTab === tab.id ? 'page' : undefined}
        onClick={() => setActiveTab(tab.id)}>{tab.label}</button>)}
    </nav>
    <div className="rm-tab-pane">
      {activeTab === 'schedule' ? <UnitSchedulePage onOpenTraining={onOpenTraining} />
        : activeTab === 'inspection' ? <InspectionPage />
        : activeTab === 'equipment' ? <EquipmentPage />
        : activeTab === 'forms' ? <FormLibraryPage />
        : <UnitPage title="예비군 정원">{forecast}</UnitPage>}
    </div>
  </section>
}
