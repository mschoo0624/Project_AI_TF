import assert from 'node:assert/strict'
import { readFileSync } from 'node:fs'
import test from 'node:test'
import ts from 'typescript'

const code = ts.transpileModule(readFileSync(new URL('./organizationTree.ts', import.meta.url), 'utf8'), {
  compilerOptions: { module: ts.ModuleKind.ESNext, target: ts.ScriptTarget.ES2022 },
}).outputText
const { indexOrganization } = await import(`data:text/javascript;base64,${Buffer.from(code).toString('base64')}`)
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
