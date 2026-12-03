// 부대관리 예시 데이터. 백엔드가 생기면 이 파일을 지우고 unitStore.ts의 읽기/쓰기를 API로 바꿉니다.
// 화면이 비어 보이지 않도록 날짜는 오늘이 속한 달을 기준으로 만듭니다.
import { dayOfMonth } from './dates'
import type { Equipment, Finding, FormDocument, InspectionRound, InspectionTemplate, InspectionTemplateId } from './types'

export const inspectionTemplates: InspectionTemplate[] = [
  { id: 'cyber', label: '사이버보안진단의 날', items: ['비밀번호 주기적 변경', '화면보호기 설정', '백신 최신 업데이트', '비인가 저장매체 사용 금지', '인터넷망/내부망 분리', '불필요한 공유폴더 해제'] },
  { id: 'document', label: '서류', items: ['편성명부 최신화', '전입·전출 서류 정리', '보류·연기 증빙서류 확인', '업무일지 결재 확인', '비밀·대외비 문서 관리대장 확인'] },
  { id: 'equipment', label: '장비', items: ['무전기 작동 확인', '배터리 충전 상태 확인', '장비 수량 대조', '고장 장비 표시 및 분리 보관'] },
  { id: 'facility', label: '시설', items: ['소화기 압력 확인', '비상구 통로 확보', '출입문·창문 잠금장치 확인', '전기 배선 상태 확인', 'CCTV 작동 확인'] },
]

// 지난 3개월 이력: 템플릿마다 이번 달 이전의 완료 항목 수를 다르게 둡니다.
export const mockRounds = (): InspectionRound[] => inspectionTemplates.flatMap((template, templateIndex) =>
  [-3, -2, -1].map((offset, monthIndex) => {
    const date = dayOfMonth(offset, 15)
    const doneCount = template.items.length - ((templateIndex + monthIndex) % 3)
    return {
      id: templateIndex * 10 + monthIndex + 1,
      templateId: template.id as InspectionTemplateId,
      month: date.slice(0, 7),
      items: template.items.map((label, index) => index < doneCount
        ? { label, checked: true, checkedAt: date, checker: '상근예비역' }
        : { label, checked: false, checkedAt: '', checker: '' }),
    }
  }))

export const mockFindings = (): Finding[] => [
  { id: 1, category: '서류', content: '전입자 편성 서류 누락 2건', action: '서류 보완 요청 완료', due: dayOfMonth(-1, 20), status: '완료' },
  { id: 2, category: '장비', content: '무전기 배터리 충전 불량', action: '', due: dayOfMonth(-1, 28), status: '미조치' },
  { id: 3, category: '사이버보안', content: '업무용 PC 화면보호기 미설정', action: '설정 점검 중', due: dayOfMonth(0, 15), status: '조치 중' },
  { id: 4, category: '시설', content: '창고 소화기 압력 미달', action: '', due: dayOfMonth(1, 10), status: '미조치' },
]

export const mockEquipment = (): Equipment[] => [
  { id: 1, name: 'VoIP 전화기', category: '통신', quantity: 4, status: '정상', location: '행정실', checkedAt: dayOfMonth(0, 3), checker: '상근예비역' },
  { id: 2, name: '무전기', category: '통신', quantity: 12, status: '정상', location: '장비창고 A', checkedAt: dayOfMonth(0, 3), checker: '상근예비역' },
  { id: 3, name: '무전기 배터리', category: '통신', quantity: 6, status: '수리', location: '장비창고 A', checkedAt: dayOfMonth(0, 3), checker: '상근예비역' },
  { id: 4, name: '업무용 PC', category: '전산', quantity: 3, status: '정상', location: '행정실', checkedAt: dayOfMonth(-1, 21), checker: '동대장' },
  { id: 5, name: '노트북', category: '전산', quantity: 2, status: '수리', location: '동대장실', checkedAt: dayOfMonth(-1, 21), checker: '동대장' },
  { id: 6, name: '프린터', category: '전산', quantity: 1, status: '불용', location: '장비창고 B', checkedAt: dayOfMonth(-2, 14), checker: '상근예비역' },
]

export const mockForms = (): FormDocument[] => [
  { id: 1, category: '보고', title: '월간 업무 실적 보고서', author: '동대장', date: dayOfMonth(-2, 5), fileName: '월간_업무_실적_보고서.txt' },
  { id: 2, category: '훈련', title: '예비군 훈련 참석 확인서', author: '동대장', date: dayOfMonth(-1, 12), fileName: '훈련_참석_확인서.txt' },
  { id: 3, category: '점검', title: '사이버보안진단의 날 점검표', author: '동대장', date: dayOfMonth(0, 2), fileName: '사이버보안_점검표.txt' },
  { id: 4, category: '행정', title: '장비 반출입 대장', author: '동대장', date: dayOfMonth(0, 9), fileName: '장비_반출입_대장.txt' },
]
