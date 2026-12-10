export type OrganizationNode = {
  id: number
  parent_id: number | null
  kind: 'root' | 'company' | 'platoon' | 'squad'
  name: string
  squad_id: number | null
  person_count: number
  planned_strength: number | null
  planned_actual: number | null
  shortfall: number | null
  category?: string | null
  category_label?: string | null
  review_count?: number
  fill_state?: FillState
}

/** Backend `fill_state`: empty (gray) · partial (amber) · full (green) · attention (red). */
export type FillState = 'empty' | 'partial' | 'full' | 'attention'
export type FillTone = 'empty' | 'partial' | 'full' | 'alert'
export type FillDisplay = { tone: FillTone; icon: string; label: string; count: string }

export const FILL_LEGEND: { tone: FillTone; icon: string; label: string }[] = [
  { tone: 'empty', icon: '○', label: '공석' },
  { tone: 'partial', icon: '◐', label: '일부 편성' },
  { tone: 'full', icon: '●', label: '만원' },
  { tone: 'alert', icon: '!', label: '과원 · 확인 필요' },
]

/** Presentation only: color, icon and text for the server-computed fill state (never decides it). */
export function fillStateDisplay(node: Pick<OrganizationNode, 'person_count' | 'planned_strength' | 'review_count' | 'fill_state'>): FillDisplay {
  const count = `${node.person_count}/${node.planned_strength ?? '—'}`
  switch (node.fill_state) {
    case 'attention': {
      const overfilled = node.planned_strength !== null && node.person_count > node.planned_strength
      const label = overfilled && node.review_count ? '과원 · 확인 필요' : overfilled ? '과원' : '확인 필요'
      return { tone: 'alert', icon: '!', label, count }
    }
    case 'full': return { tone: 'full', icon: '●', label: '만원', count }
    case 'partial': return { tone: 'partial', icon: '◐', label: '일부 편성', count }
    case 'empty': return { tone: 'empty', icon: '○', label: node.planned_strength === null ? '정원 미설정' : '공석', count }
    default: return { tone: 'empty', icon: '○', label: '상태 미확인', count }
  }
}

const kindOrder: Record<OrganizationNode['kind'], number> = { root: 0, platoon: 1, company: 2, squad: 3 }
const nameCollator = new Intl.Collator('ko', { numeric: true })

/** Build once per server response; every tree lookup uses these same indexes. */
export function indexOrganization(nodes: OrganizationNode[]) {
  const byId = new Map<number, OrganizationNode>()
  const byParent = new Map<number | null, OrganizationNode[]>()
  for (const node of nodes) {
    byId.set(node.id, node)
    const siblings = byParent.get(node.parent_id)
    if (siblings) siblings.push(node)
    else byParent.set(node.parent_id, [node])
  }
  for (const siblings of byParent.values()) {
    siblings.sort((a, b) => kindOrder[a.kind] - kindOrder[b.kind] || nameCollator.compare(a.name, b.name))
  }
  const childrenOf = (id: number | null) => byParent.get(id) ?? []
  const pathTo = (id: number): OrganizationNode[] => {
    const result: OrganizationNode[] = []
    const visited = new Set<number>()
    let node = byId.get(id)
    while (node && !visited.has(node.id)) {
      visited.add(node.id)
      result.push(node)
      node = node.parent_id === null ? undefined : byId.get(node.parent_id)
    }
    return result.reverse()
  }
  const descendantsOf = (id: number): OrganizationNode[] => {
    const result: OrganizationNode[] = []
    const visited = new Set([id])
    const pending = [...childrenOf(id)].reverse()
    while (pending.length) {
      const node = pending.pop()!
      if (visited.has(node.id)) continue
      visited.add(node.id)
      result.push(node)
      const children = childrenOf(node.id)
      for (let i = children.length - 1; i >= 0; i--) pending.push(children[i])
    }
    return result
  }
  return { byId, childrenOf, pathTo, descendantsOf }
}
