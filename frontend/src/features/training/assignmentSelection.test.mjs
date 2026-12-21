import assert from 'node:assert/strict'
import { createRequire } from 'node:module'
import test from 'node:test'
import { loadTypescript } from '../../../tests/support/load-typescript.mjs'

const require = createRequire(import.meta.url)
const load = (file, dependencies = {}) => loadTypescript(new URL(file, import.meta.url), {
  dependencies, stubRelativeImports: true,
})
const helpers = load('./assignmentSelection.ts')
const nodes = node => Array.isArray(node) ? node.flatMap(nodes)
  : node && typeof node === 'object' ? [node, ...nodes(node.props?.children)] : []
const text = node => typeof node === 'string' || typeof node === 'number' ? String(node)
  : Array.isArray(node) ? node.map(text).join('') : text(node?.props?.children ?? '')
const findButton = (tree, label) => nodes(tree).find(node => node.type === 'button' && text(node) === label)
const fixture = () => ({
  schedule: { id: 7, title: '합성 일정', training_type: '기본훈련', training_round: 1, service_year: 5,
    status: 'scheduled', version: 1, sessions: [{ session_date: '2027-01-15' }] },
  counts: { assignable: 2, assigned: 1, unavailable: 1, all: 4 },
  unavailable_by_reason: { '3차 대상': 1 }, as_of: '2026-12-15T12:00:00+09:00',
  people: ['A', 'B', 'C', 'D'].map((id, index) => ({
    military_number: id, name: `인원${id}`, branch: index === 1 ? '해군' : '육군',
    rank: '병장', service_year: 5, specialty: '1111', personnel_category: '병사',
    registration_status: 'active', training_round: index === 3 ? 3 : 1,
    assignment_state: index < 2 ? 'assignable' : index === 2 ? 'assigned' : 'unavailable',
    assignment_reason: index === 2 ? '이미 이 일정에 부과됨' : index === 3 ? '3차 대상' : null,
    hours_state: 'remaining', hours_label: '잔여 8시간', warnings: [],
  })),
})

async function harness() {
  const state = [], effects = [], requests = []
  let cursor = 0, first = true, candidates = fixture(), failure = null
  const { default: Panel } = load('./AssignmentSelectionPanel.tsx', {
    react: {
      ...require('react'),
      useState(initial) {
        const index = cursor++
        if (!(index in state)) state[index] = typeof initial === 'function' ? initial() : initial
        return [state[index], value => { state[index] = typeof value === 'function' ? value(state[index]) : value }]
      },
      useRef(initial) {
        const index = cursor++
        if (!(index in state)) state[index] = { current: initial }
        return state[index]
      },
      useMemo: factory => factory(),
      useEffect(callback) { if (first) effects.push(callback) },
    },
    './assignmentSelection': {
      ...helpers,
      assignmentCandidates: async () => {
        if (failure) throw new helpers.AssignmentRequestError(failure)
        return structuredClone(candidates)
      },
      assignmentRequest: async (url, options) => {
        requests.push({ url, options })
        return { assigned: JSON.parse(options.body).person_ids.map(military_number => ({ military_number })) }
      },
    },
    '../resource/personStatus': { personStatusLabel: () => '활성' },
  })
  const result = {
    requests,
    setData(value) { candidates = value },
    setError(value) { failure = value },
    render() {
      cursor = 0
      return Panel({ schedules: [candidates.schedule], initialScheduleId: '7', canWrite: true, onAssigned() {} })
    },
    async settle() { await new Promise(resolve => setImmediate(resolve)); return result.render() },
  }
  result.render()
  first = false
  effects.forEach(callback => callback())
  await result.settle()
  return result
}

test('name and military-number buttons open the shared read-only drawer without changing checkboxes', async () => {
  const h = await harness()
  let tree = h.render()
  nodes(tree).find(node => node.props?.['aria-label'] === '인원A 선택').props.onChange()
  tree = h.render()
  findButton(tree, '인원A').props.onClick()
  tree = h.render()
  assert.equal(nodes(tree).find(node => node.props?.detailPersonId === 'A').props.detailReadOnly, true)
  assert.equal(nodes(tree).find(node => node.props?.['aria-label'] === '인원A 선택').props.checked, true)
  assert.match(text(tree), /1명 선택/)
  nodes(tree).find(node => node.props?.drawer).props.onClose()
  tree = h.render()
  nodes(tree).find(node => node.props?.['aria-label'] === '인원B 군번 B 상세').props.onClick()
  assert.ok(nodes(h.render()).some(node => node.props?.detailPersonId === 'B'))
  assert.match(text(h.render()), /1명 선택/)
})

test('server filters/counts are used and unavailable rows have no selection input', async () => {
  const h = await harness()
  assert.match(text(h.render()), /부과 가능 2/)
  findButton(h.render(), '전체 4').props.onClick()
  const tree = h.render()
  for (const id of ['C', 'D']) {
    const row = nodes(tree).find(node => node.props?.['data-person'] === id)
    assert.equal(nodes(row).some(node => node.type === 'input'), false)
  }
  nodes(tree).find(node => node.props?.['aria-label'] === '현재 목록의 부과 가능한 인원 전체 선택').props.onChange()
  assert.match(text(h.render()), /2명 선택/)
  findButton(h.render(), '이미 부과 1').props.onClick()
  assert.deepEqual(nodes(h.render()).filter(node => node.props?.['data-person']).map(node => node.props['data-person']), ['C'])
})

test('select-all is limited to assignable visible search results and review contains exactly the selection', async () => {
  const h = await harness()
  const search = nodes(h.render()).find(node => node.type === 'input' && node.props.type === 'search')
  search.props.onChange({ target: { value: '인원B' } })
  nodes(h.render()).find(node => node.props?.['aria-label'] === '현재 목록의 부과 가능한 인원 전체 선택').props.onChange()
  assert.match(text(h.render()), /1명 선택/)
  findButton(h.render(), '부과 검토 (1)').props.onClick()
  const tree = await h.settle()
  const review = nodes(tree).find(node => node.props?.title === '훈련부과 검토')
  assert.ok(review)
  assert.match(text(review), /인원B/)
  assert.doesNotMatch(text(review), /인원A/)
  assert.equal(h.requests.length, 0)
})

test('space on an assignable row selects it without opening the drawer', async () => {
  const h = await harness()
  const row = nodes(h.render()).find(node => node.props?.['data-person'] === 'A')
  const target = {}
  let prevented = false
  row.props.onKeyDown({ key: ' ', target, currentTarget: target, preventDefault() { prevented = true } })
  assert.equal(prevented, true)
  assert.match(text(h.render()), /1명 선택/)
  assert.equal(nodes(h.render()).some(node => node.props?.drawer), false)
})

for (const [kind, title] of [
  ['validation', '부과할 수 없는 인원이 있습니다'], ['stale', '목록이 변경되었습니다'],
  ['permission', '권한이 없습니다'], ['network', '서버에 연결하지 못했습니다'], ['server', '요청을 처리하지 못했습니다'],
]) {
  test(`${kind} dialog preserves selection and search filters`, async () => {
    const h = await harness()
    nodes(h.render()).find(node => node.props?.['aria-label'] === '인원A 선택').props.onChange()
    nodes(h.render()).find(node => node.type === 'input' && node.props.type === 'search').props.onChange({ target: { value: '인원A' } })
    h.setError({ kind, title, message: '사유 확인', next: '다시 확인해 주세요.', requestId: 'test', issues: [] })
    findButton(h.render(), '부과 검토 (1)').props.onClick()
    const tree = await h.settle()
    assert.ok(nodes(tree).some(node => node.props?.alert && node.props.title === title))
    assert.match(text(tree), /1명 선택/)
    assert.equal(nodes(tree).find(node => node.type === 'input' && node.props.type === 'search').props.value, '인원A')
  })
}

test('fresh validation detects changed selected people and continuing excludes only invalid IDs', async () => {
  const h = await harness()
  nodes(h.render()).find(node => node.props?.['aria-label'] === '현재 목록의 부과 가능한 인원 전체 선택').props.onChange()
  const changed = fixture()
  changed.people[0].assignment_state = 'unavailable'
  changed.people[0].assignment_reason = '3차 대상'
  h.setData(changed)
  findButton(h.render(), '부과 검토 (2)').props.onClick()
  let tree = await h.settle()
  assert.match(text(tree), /인원A \(A\)/)
  findButton(tree, '제외하고 계속').props.onClick()
  tree = await h.settle()
  assert.match(text(tree), /1명 선택/)
  const review = nodes(tree).find(node => node.props?.title === '훈련부과 검토')
  assert.match(text(review), /인원B/)
  assert.doesNotMatch(text(review), /인원A/)
})

test('confirmation submits exactly the reviewed selection once and clears only that selection', async () => {
  const h = await harness()
  nodes(h.render()).find(node => node.props?.['aria-label'] === '인원B 선택').props.onChange()
  findButton(h.render(), '부과 검토 (1)').props.onClick()
  await h.settle()
  findButton(h.render(), '부과 확정').props.onClick()
  const tree = await h.settle()
  assert.equal(h.requests.length, 1)
  assert.deepEqual(JSON.parse(h.requests[0].options.body), { person_ids: ['B'] })
  assert.match(text(tree), /1명에게 훈련을 부과했습니다./)
  assert.match(text(tree), /0명 선택/)
})

test('a schedule changed after review requires refresh without submitting or dropping the selection', async () => {
  const h = await harness()
  nodes(h.render()).find(node => node.props?.['aria-label'] === '인원A 선택').props.onChange()
  findButton(h.render(), '부과 검토 (1)').props.onClick()
  await h.settle()
  const changed = fixture()
  changed.schedule.version += 1
  h.setData(changed)
  findButton(h.render(), '부과 확정').props.onClick()
  const tree = await h.settle()
  assert.ok(nodes(tree).some(node => node.props?.alert && node.props.title === '목록이 변경되었습니다'))
  assert.equal(h.requests.length, 0)
  assert.match(text(tree), /1명 선택/)
})

test('HTTP errors are Korean, grouped per person, and never leak technical detail', async () => {
  for (const status of [401, 403, 409, 422, 500]) {
    const module = load('./assignmentSelection.ts', { '../auth/auth': {
      apiBase: () => '',
      authenticatedFetch: async () => new Response(JSON.stringify({ detail: status === 422
        ? { errors: [{ person_id: 'A', error: 'Person is already on this roster' }] }
        : status === 409 ? 'Roster can only be changed for scheduled events' : 'Traceback InternalServerError' }),
      { status, headers: { 'Content-Type': 'application/json', 'X-Request-ID': 'server-reference' } }),
    } })
    await assert.rejects(module.assignmentRequest('/test'), error => {
      assert.equal(error.failure.requestId, 'server-reference')
      assert.match(error.failure.title, /[가-힣]/)
      assert.doesNotMatch(JSON.stringify(error.failure), /Traceback|InternalServerError/)
      if (status === 422) assert.deepEqual(error.failure.issues, [{ person_id: 'A', reason: '이미 이 일정에 부과됨' }])
      return true
    })

  }
})

test('assignment requests retain a denied session for the dialog while ordinary requests keep logout behavior', async () => {
  const previousWindow = globalThis.window
  const previousFetch = globalThis.fetch
  const storage = new Map([
    ['project-ai-tf.access-token', 'synthetic-only'],
    ['project-ai-tf.auth-user', JSON.stringify({ id: 1, role: 'scheduler' })],
  ])
  let changes = 0
  globalThis.window = {
    localStorage: { getItem: key => storage.get(key) ?? null, removeItem: key => storage.delete(key) },
    dispatchEvent: () => { changes += 1 },
  }
  globalThis.fetch = async (_, options) => {
    assert.equal(options.headers.get('Authorization'), 'Bearer synthetic-only')
    return new Response(null, { status: 401 })
  }
  try {
    const auth = load('../auth/auth.ts')
    const module = load('./assignmentSelection.ts', { '../auth/auth': auth })
    await assert.rejects(module.assignmentRequest('/test'), error => error.failure.kind === 'permission')
    assert.equal(storage.has('project-ai-tf.access-token'), true)
    assert.equal(changes, 0)
    await auth.authenticatedFetch('/test')
    assert.equal(storage.has('project-ai-tf.access-token'), false)
    assert.equal(changes, 1)
  } finally {
    globalThis.window = previousWindow
    globalThis.fetch = previousFetch
  }
})
