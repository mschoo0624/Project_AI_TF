import assert from 'node:assert/strict'
import { readFileSync } from 'node:fs'
import test from 'node:test'
import ts from 'typescript'

const code = ts.transpileModule(readFileSync(new URL('./organizationTree.ts', import.meta.url), 'utf8'), {
  compilerOptions: { module: ts.ModuleKind.ESNext, target: ts.ScriptTarget.ES2022 },
}).outputText
const { indexOrganization, fillStateDisplay, FILL_LEGEND } = await import(`data:text/javascript;base64,${Buffer.from(code).toString('base64')}`)
const node = (id, parent_id, kind = 'squad') => ({ id, parent_id, kind, name: `부대${id}`, squad_id: kind === 'squad' ? id : null })

test('indexed tree orders sibling squads by number, not node ID, and keeps the exact selected subtree', () => {
  const nodes = [node(1, null, 'root'), node(4, 1, 'company'), node(3, 1, 'platoon'),
    { ...node(6, 3), name: '10분대' }, { ...node(7, 3), name: '2분대' }, node(8, 4), node(9, 1)]
  const original = structuredClone(nodes)
  const tree = indexOrganization(nodes)
  assert.deepEqual(tree.childrenOf(1).map(item => item.id), [3, 4, 9])
  assert.deepEqual(tree.descendantsOf(3).map(item => item.id), [7, 6])
  assert.deepEqual(tree.pathTo(7).map(item => item.id), [1, 3, 7])
  assert.deepEqual(tree.pathTo(999), [])
  assert.deepEqual(tree.childrenOf(999), [])
  assert.deepEqual(nodes, original)
})

test('deep hierarchies use indexed iteration and malformed cycles terminate', () => {
  const count = 10000
  const tree = indexOrganization(Array.from({ length: count }, (_, i) => node(i, i ? i - 1 : null)))
  assert.equal(tree.descendantsOf(0).length, count - 1)
  assert.equal(tree.pathTo(count - 1).length, count)
  const malformed = indexOrganization([node(1, 2), node(2, 1), node(3, 1)])
  assert.deepEqual(malformed.descendantsOf(1).map(item => item.id), [2, 3])
  assert.deepEqual(malformed.pathTo(1).map(item => item.id), [2, 1])
})

test('fill state display follows the backend fill_state and never relies on color alone', () => {
  const squad = (fill_state, person_count, planned_strength = 11, review_count = 0) =>
    fillStateDisplay({ fill_state, person_count, planned_strength, review_count })
  assert.deepEqual(squad('empty', 0), { tone: 'empty', icon: '○', label: '공석', count: '0/11' })
  assert.deepEqual(squad('partial', 7), { tone: 'partial', icon: '◐', label: '일부 편성', count: '7/11' })
  assert.deepEqual(squad('full', 11), { tone: 'full', icon: '●', label: '만원', count: '11/11' })
  assert.equal(squad('attention', 12).label, '과원')
  assert.equal(squad('attention', 5, 11, 2).label, '확인 필요')
  assert.equal(squad('attention', 12, 11, 1).label, '과원 · 확인 필요')
  assert.equal(squad('attention', 5, 11, 2).tone, 'alert')
  // The server decides the state; a full-looking count with a partial state stays amber.
  assert.equal(squad('partial', 11).tone, 'partial')
  assert.deepEqual(fillStateDisplay({ fill_state: 'empty', person_count: 0, planned_strength: null }),
    { tone: 'empty', icon: '○', label: '정원 미설정', count: '0/—' })
  assert.equal(fillStateDisplay({ person_count: 3, planned_strength: 11 }).label, '상태 미확인')
  assert.deepEqual(FILL_LEGEND.map(item => item.tone), ['empty', 'partial', 'full', 'alert'])
  assert.ok(FILL_LEGEND.every(item => item.icon && item.label))
})
