import assert from 'node:assert/strict'
import { readFileSync } from 'node:fs'
import test from 'node:test'
import ts from 'typescript'

const code = ts.transpileModule(readFileSync(new URL('./planEdit.ts', import.meta.url), 'utf8'), {
  compilerOptions: { module: ts.ModuleKind.ESNext, target: ts.ScriptTarget.ES2022 },
}).outputText
const plan = await import(`data:text/javascript;base64,${Buffer.from(code).toString('base64')}`)

const preview = {
  squads: [
    { squad_id: 1, capacity: 3, current_count: 1, proposed: [{ military_number: 'A' }, { military_number: 'B' }] },
    { squad_id: 2, capacity: 2, current_count: 0, proposed: [{ military_number: 'C' }] },
  ],
  available: [{ people: [{ military_number: 'D' }] }, { people: [] }, { people: [{ military_number: 'E' }, { military_number: 'A' }] }],
}

test('initial plan seats proposed people and leaves other available people unplaced', () => {
  const placements = plan.initialPlacements(preview.squads, preview.available)
  assert.deepEqual(placements, [
    { military_number: 'A', squad_id: 1 }, { military_number: 'B', squad_id: 1 },
    { military_number: 'C', squad_id: 2 }, { military_number: 'D', squad_id: null }, { military_number: 'E', squad_id: null },
  ])
  assert.deepEqual(plan.requestPlacements(placements).map(item => item.military_number), ['A', 'B', 'C'])
  assert.equal(plan.planVacancies(preview.squads, placements), 1)
})

test('move and swap keep the placement order and never mutate the original plan', () => {
  const original = plan.initialPlacements(preview.squads, preview.available)
  const snapshot = structuredClone(original)
  const moved = plan.applyDrop(original, 'D', { kind: 'squad', squadId: 2 })
  assert.deepEqual(moved.map(item => item.squad_id), [1, 1, 2, 2, null])
  const unplaced = plan.applyDrop(moved, 'A', { kind: 'squad', squadId: null })
  assert.equal(unplaced[0].squad_id, null)
  const swapped = plan.applyDrop(original, 'A', { kind: 'person', personId: 'C' })
  assert.deepEqual(swapped.map(item => [item.military_number, item.squad_id]),
    [['A', 2], ['B', 1], ['C', 1], ['D', null], ['E', null]])
  const intoPool = plan.swapPeople(original, 'B', 'E')
  assert.deepEqual(intoPool.filter(item => item.squad_id === null).map(item => item.military_number), ['B', 'D'])
  assert.ok(plan.samePlacements(plan.swapPeople(original, 'A', 'B'), original))
  assert.ok(plan.samePlacements(plan.movePerson(original, 'missing', 2), original))
  assert.ok(plan.samePlacements(plan.swapPeople(original, 'A', 'missing'), original))
  assert.ok(!plan.samePlacements(swapped, original))
  assert.deepEqual(original, snapshot)
})

test('summary text, exclusion chips and criteria reordering', () => {
  assert.equal(plan.planSummary('expected', 7, 4), '예상 편성 7명 · 빈자리 4개')
  assert.equal(plan.planSummary('confirmed', 0, 0), '신규 편성 0명 · 빈자리 0개')
  assert.deepEqual(plan.exclusionChips({ '보류': 1, '소속 불일치': 3, '연기': 0, '고발': 1 }),
    [{ reason: '소속 불일치', count: 3 }, { reason: '고발', count: 1 }, { reason: '보류', count: 1 }])
  assert.deepEqual(plan.exclusionChips(null), [])
  assert.deepEqual(plan.moveCriterion(plan.PRIORITY_CRITERIA, 2, -1), ['보병', '기타', '운전병'])
  assert.deepEqual(plan.moveCriterion(plan.PRIORITY_CRITERIA, 0, -1), ['보병', '운전병', '기타'])
})

test('blocked-reason line and seated squad ids for the stepper', () => {
  assert.equal(plan.blockedSummary({ '분대 구분 불일치': 3, '군별 불일치': 2, '정원 초과': 0 }),
    '배치 불가: 분대 구분 불일치 3 · 군별 불일치 2')
  assert.equal(plan.blockedSummary({}), '')
  assert.equal(plan.blockedSummary(null), '')
  const placements = plan.initialPlacements(preview.squads, preview.available)
  assert.deepEqual([...plan.seatedSquadIds(placements)].sort(), [1, 2])
  assert.deepEqual([...plan.seatedSquadIds(plan.movePerson(placements, 'C', null))], [1])
})

const fullSquad = {
  squads: [{
    squad_id: 1, capacity: 2, current_count: 1,
    members: [{ military_number: 'S' }], proposed: [{ military_number: 'P' }],
  }],
  available: [{ people: [{ military_number: 'X' }] }],
}

test('substitute keeps a full squad at capacity and returns the swapped-out person to the pool', () => {
  const initial = plan.initialPlacements(fullSquad.squads, fullSquad.available)
  assert.deepEqual(initial, [
    { military_number: 'S', squad_id: 1, origin: 1 }, { military_number: 'P', squad_id: 1 },
    { military_number: 'X', squad_id: null },
  ])
  assert.deepEqual(plan.requestPlacements(initial), [{ military_number: 'P', squad_id: 1 }])
  assert.deepEqual(plan.releasedMembers(initial), [])
  assert.equal(plan.planVacancies(fullSquad.squads, initial), 0)

  const swapped = plan.substitute(initial, 'X', 'S')
  assert.equal(plan.squadOccupancy(fullSquad.squads[0], swapped), 2)
  assert.equal(plan.planVacancies(fullSquad.squads, swapped), 0)
  assert.deepEqual(plan.requestPlacements(swapped).map(item => item.military_number).sort(), ['P', 'X'])
  assert.deepEqual(plan.releasedMembers(swapped), ['S'])
  assert.equal(plan.changedSeats(initial, swapped), 1)

  // The released member can take the proposed seat back (a second swap), and an unknown
  // candidate listed only by the backend pool is added to the plan.
  const back = plan.substitute(swapped, 'S', 'P')
  assert.deepEqual(plan.releasedMembers(back), [])
  assert.deepEqual(plan.requestPlacements(back), [{ military_number: 'X', squad_id: 1 }])
  const added = plan.substitute(initial, 'NEW', 'P')
  assert.deepEqual(added.at(-1), { military_number: 'NEW', squad_id: 1 })
  assert.equal(plan.squadOccupancy(fullSquad.squads[0], added), 2)

  // No-ops: unseated member, same squad, self swap.
  assert.ok(plan.samePlacements(plan.substitute(initial, 'P', 'X'), initial))
  assert.ok(plan.samePlacements(plan.substitute(initial, 'P', 'S'), initial))
  assert.ok(plan.samePlacements(plan.substitute(initial, 'S', 'S'), initial))
})

test('pool search and 주특기 filter are display-only', () => {
  const rows = [
    { name: '김철수', military_number: '23-12345678', specialty: '111101' },
    { name: '이영희', military_number: '22-87654321', specialty: '311101' },
    { name: '박민수', military_number: '21-11112222', specialty: null },
  ]
  assert.deepEqual(plan.filterPool(rows, '영희', '').map(row => row.name), ['이영희'])
  assert.deepEqual(plan.filterPool(rows, '23-', '').map(row => row.name), ['김철수'])
  assert.deepEqual(plan.filterPool(rows, '', '311101').map(row => row.name), ['이영희'])
  assert.equal(plan.filterPool(rows, '  ', '').length, 3)
  assert.deepEqual(plan.specialtyOptions(rows), ['', '111101', '311101'])
})
