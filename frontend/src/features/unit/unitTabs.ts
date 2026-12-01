export type UnitTabId = 'schedule' | 'inspection' | 'equipment' | 'forms' | 'forecast'

export const unitTabs: { id: UnitTabId; label: string }[] = [
  { id: 'schedule', label: '부대 일정' },
  { id: 'inspection', label: '점검·감사' },
  { id: 'equipment', label: '장비·물자' },
  { id: 'forms', label: '양식 자료실' },
  { id: 'forecast', label: '예비군 정원' },
]
