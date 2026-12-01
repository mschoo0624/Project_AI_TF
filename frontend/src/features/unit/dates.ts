const pad = (value: number) => String(value).padStart(2, '0')

export const toDateKey = (d: Date) => `${d.getFullYear()}-${pad(d.getMonth() + 1)}-${pad(d.getDate())}`
export const toMonthKey = (d: Date) => toDateKey(d).slice(0, 7)
export const todayKey = () => toDateKey(new Date())
export const thisMonthKey = () => toMonthKey(new Date())
/** 이번 달에서 offset개월 떨어진 달의 day일 */
export const dayOfMonth = (offset: number, day: number) => {
  const now = new Date()
  return toDateKey(new Date(now.getFullYear(), now.getMonth() + offset, day))
}
export const isDateKey = (value: string) => /^\d{4}-\d{2}-\d{2}$/.test(value)
export const shortDate = (value: string) => value.slice(2).replace(/-/g, '.')
