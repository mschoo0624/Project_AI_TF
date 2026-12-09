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
