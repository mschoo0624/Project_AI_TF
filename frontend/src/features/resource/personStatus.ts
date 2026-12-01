const PERSON_STATUS_LABELS: Record<string, string> = {
  active: '복무 중', on_leave: '휴가 중', inactive: '비활성', overseas: '국외 체류', 보류: '보류',
}

export const personStatusLabel = (status: string) => PERSON_STATUS_LABELS[status] ?? status
