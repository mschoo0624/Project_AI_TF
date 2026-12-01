// 부대관리 데이터 타입. 백엔드를 연결할 때 API 응답을 이 모양에 맞추면 화면은 그대로 씁니다.
// 날짜는 모두 YYYY-MM-DD, 월은 YYYY-MM입니다.

export type ScheduleSource = '상급부대' | '동대 자체'
export type ScheduleStatus = '예정' | '준비 중' | '준비 완료'
export type ScheduleTask = { id: number; label: string; done: boolean }
export type UnitSchedule = {
  id: number
  unit_code: string
  /** 서버의 수정 번호. 저장할 때 함께 보내 덮어쓰기를 막습니다. */
  version: number
  date: string
  title: string
  source: ScheduleSource
  status: ScheduleStatus
  manager: string
  tasks: ScheduleTask[]
}

export type InspectionTemplateId = 'cyber' | 'document' | 'equipment' | 'facility'
export type InspectionTemplate = { id: InspectionTemplateId; label: string; items: string[] }
export type InspectionItem = { label: string; checked: boolean; checkedAt: string; checker: string }
/** 한 템플릿의 한 달치 점검 */
export type InspectionRound = { id: number; templateId: InspectionTemplateId; month: string; items: InspectionItem[] }

export type FindingCategory = '사이버보안' | '서류' | '장비' | '시설' | '기타'
export type FindingStatus = '미조치' | '조치 중' | '완료'
export type Finding = {
  id: number
  category: FindingCategory
  content: string
  action: string
  due: string
  status: FindingStatus
}

export type EquipmentCategory = '통신' | '전산' | '기타'
export type EquipmentStatus = '정상' | '수리' | '불용'
export type Equipment = {
  id: number
  name: string
  category: EquipmentCategory
  quantity: number
  status: EquipmentStatus
  location: string
  checkedAt: string
  checker: string
}

export type FormCategory = '보고' | '훈련' | '점검' | '행정'
export type FormDocument = {
  id: number
  category: FormCategory
  title: string
  author: string
  date: string
  fileName: string
  /** 업로드한 파일 내용(data URL). 예시 항목에는 없습니다. */
  fileData?: string
}
