import assert from 'node:assert/strict'
import test from 'node:test'
import { createRequire } from 'node:module'
import { loadTypescript } from '../../../tests/support/load-typescript.mjs'

const require = createRequire(import.meta.url)
const load = (name, dependencies = {}) => loadTypescript(new URL(name, import.meta.url), { dependencies, stubRelativeImports: true })
const person = { military_number: 'TEST-001', name: '합성인원', branch: '육군', rank: '병장', service_year: 2,
  unit: '합성 동대', position: '소총수', specialty: '1111', status: 'active', mobilization_status: '동원미지정',
  operational_statuses: ['편성 가능'], squad_id: null, training_hours_summary: null, callup_unit: '합성부대',
  assembly_time: 'M+1일 14시', response_time: '6H 이내', address: '합성 주소' }
const nodes = node => Array.isArray(node) ? node.flatMap(nodes)
  : node && typeof node === 'object' ? [node, ...nodes(node.props?.children)] : []
const label = node => typeof node === 'string' || typeof node === 'number' ? String(node)
  : Array.isArray(node) ? node.map(label).join('') : label(node?.props?.children ?? '')

async function harness(tab = 'training', readOnly = false) {
  const hooks = [], effects = [], navigations = []
  let cursor = 0, first = true, dirty = false
  const originalFetch = globalThis.fetch
  globalThis.fetch = async url => new Response(JSON.stringify(url.endsWith('/persons/roster') ? [person]
    : url.endsWith('/training-hours') ? { records: [], progress: [], recalculation_audit: [] } : []), { status: 200 })
  const Profile = () => null
  const { default: Roster } = load('./ResourceRosterPage.tsx', {
    react: {
      ...require('react'),
      useState(initial) {
        const index = cursor++
        if (!(index in hooks)) hooks[index] = typeof initial === 'function' ? initial() : initial
        return [hooks[index], value => { hooks[index] = typeof value === 'function' ? value(hooks[index]) : value; dirty = true }]
      },
      useRef(initial) {
        const index = cursor++
        if (!(index in hooks)) hooks[index] = { current: initial }
        return hooks[index]
      },
      useMemo: callback => callback(),
      useEffect(callback) { if (first) effects.push(callback) },
    },
    '../auth/auth': { readAuth: () => null },
    './rosterColumns': load('./rosterColumns.ts'),
    './personStatus': load('./personStatus.ts'),
    './PersonProfileFields': { default: Profile, __esModule: true },
  })
  const props = { revision: 0, onDataChanged() {}, linkedPersonId: person.military_number, linkedDetailTab: tab,
    detailReadOnly: readOnly, onPersonDetailNavigate: (...args) => navigations.push(args) }
  const render = () => {
    let tree
    do { cursor = 0; dirty = false; tree = Roster(props) } while (dirty)
    return tree
  }
  try {
    render(); first = false
    effects.forEach(effect => effect())
    await new Promise(resolve => setImmediate(resolve))
    return { render, props, Profile, navigations }
  } finally { globalThis.fetch = originalFetch }
}

test('the detail has exactly two main tabs and the unchanged profile editor lives inside the card panel', async () => {
  const h = await harness('card')
  const tree = h.render()
  assert.deepEqual(nodes(tree).filter(node => node.props?.role === 'tab').map(label), ['훈련현황', '편성카드'])
  assert.equal(nodes(tree).some(node => node.type === 'summary' && /인적사항 펼치기/.test(label(node))), false)
  const card = nodes(tree).find(node => node.props?.role === 'tabpanel' && node.props.id.endsWith('-card'))
  const training = nodes(tree).find(node => node.props?.role === 'tabpanel' && node.props.id.endsWith('-training'))
  assert.equal(card.props.hidden, false)
  assert.equal(training.props.hidden, true)
  const profile = nodes(card).find(node => node.type === h.Profile)
  assert.deepEqual(profile.props.person, person)
  assert.equal(profile.props.readOnly, false)
  assert.equal(nodes(training).some(node => node.props?.['aria-label'] === '훈련현황 보기'), false)
  assert.equal(nodes(training).some(node => node.props?.currentYear === person.service_year && typeof node.props?.onEditYear === 'function'), true)
  nodes(tree).find(node => node.props?.role === 'tab' && label(node) === '훈련현황').props.onClick()
  const changed = h.render()
  assert.ok(nodes(changed).some(node => node.type === h.Profile))
  assert.deepEqual(h.navigations.at(-1), [person.military_number, 'training', true])
})

test('read-only embedded details retain read-only profile behavior and route changes open/close selection', async () => {
  const h = await harness('training', true)
  assert.equal(nodes(h.render()).find(node => node.type === h.Profile).props.readOnly, true)
  h.props.linkedDetailTab = 'card'
  assert.equal(nodes(h.render()).find(node => node.props?.role === 'tabpanel' && node.props.id.endsWith('-card')).props.hidden, false)
  h.props.linkedPersonId = null
  assert.equal(nodes(h.render()).some(node => node.type === h.Profile), false)
})

test('a person deep link returns to the people subtab after visiting transfer intake', () => {
  const hooks = [], navigations = []
  let cursor = 0, dirty = false
  const Roster = () => null
  const { default: ResourceManagement } = load('./ResourceManagement.tsx', {
    react: {
      ...require('react'),
      useState(initial) {
        const index = cursor++
        if (!(index in hooks)) hooks[index] = typeof initial === 'function' ? initial() : initial
        return [hooks[index], value => { hooks[index] = typeof value === 'function' ? value(hooks[index]) : value; dirty = true }]
      },
      useEffect() {},
    },
    './resourceTabs': load('./resourceTabs.ts'),
    './ResourceRosterPage': { default: Roster, __esModule: true },
  })
  const props = { selectedTab: 'roster', detailRoute: { person: person.military_number, tab: 'card' },
    onPersonDetailNavigate: (...args) => navigations.push(args) }
  const render = () => {
    let tree
    do { cursor = 0; dirty = false; tree = ResourceManagement(props) } while (dirty)
    return tree
  }
  nodes(render()).find(node => node.type === 'button' && label(node).startsWith('전입자')).props.onClick()
  assert.deepEqual(navigations.at(-1), [null, 'training'])
  props.detailRoute = { person: null, tab: 'training' }
  let tree = render()
  assert.equal(nodes(tree).find(node => node.props?.className === 'rm-roster-subtab-pane' && nodes(node).some(child => child.type === Roster)).props.hidden, true)
  props.detailRoute = { person: person.military_number, tab: 'card' }
  tree = render()
  assert.equal(nodes(tree).find(node => node.props?.className === 'rm-roster-subtab-pane' && nodes(node).some(child => child.type === Roster)).props.hidden, false)
})
