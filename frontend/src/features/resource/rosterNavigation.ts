export type PersonDetailTab = 'training' | 'card'
export type RosterRoute = { person: string | null; tab: PersonDetailTab }
export const ROSTER_ROUTE_EVENT = 'roster-route-change'

export function readRosterRoute(location: Pick<Location, 'pathname' | 'search'>): RosterRoute | null {
  if (location.pathname !== '/roster') return null
  const params = new URLSearchParams(location.search)
  return { person: params.get('person') || null, tab: params.get('tab') === 'card' ? 'card' : 'training' }
}

export function rosterDetailUrl(person: string | null, tab: PersonDetailTab = 'training'): string {
  const params = new URLSearchParams()
  if (person) { params.set('person', person); params.set('tab', tab) }
  return `/roster${params.size ? `?${params}` : ''}`
}

export function navigateRosterDetail(person: string | null, tab: PersonDetailTab, replace = false): void {
  const url = rosterDetailUrl(person, tab)
  if (`${window.location.pathname}${window.location.search}` === url) return
  window.history[replace ? 'replaceState' : 'pushState'](window.history.state, '', url)
  window.dispatchEvent(new Event(ROSTER_ROUTE_EVENT))
}
