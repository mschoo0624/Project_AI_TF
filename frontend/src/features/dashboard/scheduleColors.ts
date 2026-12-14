<<<<<<< HEAD
// 홈과 마이페이지 달력이 함께 쓰는 일정 중요도 색상
=======
// 홈 화면과 마이페이지 달력이 함께 쓰는 일정 중요도 색상
>>>>>>> frontend
import type { ScheduleColor } from './scheduleStore'

export const scheduleColors: Record<ScheduleColor, { label: string; color: string }> = {
  high: { label: '중요', color: '#e5484d' },
  normal: { label: '보통', color: '#2563eb' },
  low: { label: '참고', color: '#22a05b' },
}
export const scheduleColorOrder: ScheduleColor[] = ['high', 'normal', 'low']
