import assert from 'node:assert/strict'
import test from 'node:test'
import { createRequire } from 'node:module'
import { loadTypescript } from '../../../tests/support/load-typescript.mjs'

const require = createRequire(import.meta.url)
const load = (file, options = {}) => loadTypescript(new URL(file, import.meta.url), { stubRelativeImports: true, ...options })
const nodes = node => Array.isArray(node) ? node.flatMap(nodes) : node && typeof node === 'object'
  ? [node, ...nodes(node.props?.children)] : []
const response = value => new Response(JSON.stringify(value), { status: 200 })
const person = id => ({ military_number: id, name: id, branch: '육군', rank: '병장', service_year: 2,
  operational_statuses: [], squad_id: null, training_hours_summary: null })
const records = id => ({ records: [{ id: id === 'A' ? 1 : 2, person_id: id, education_year: 2 }], progress: [], recalculation_audit: [] })

function harness(t, file, props, dependencies = {}, exportName = 'default') {
  const ownsWindow = !globalThis.window
  if (ownsWindow) {
    globalThis.window = { innerWidth: 1920, addEventListener() {}, removeEventListener() {} }
  }
  const slots = [], effects = []
  let cursor = 0, dirty = false
  const react = {
    ...require('react'),
    useState(initial) {
      const index = cursor++
      if (!(index in slots)) slots[index] = typeof initial === 'function' ? initial() : initial
      return [slots[index], value => {
        const next = typeof value === 'function' ? value(slots[index]) : value
        if (!Object.is(next, slots[index])) { slots[index] = next; dirty = true }
      }]
    },
    useRef(initial) { const index = cursor++; return slots[index] ??= { current: initial } },
    useMemo: callback => callback(),
    useEffect(effect, deps) {
      const index = cursor++, previous = slots[index]
      if (previous && deps.every((value, i) => Object.is(value, previous.deps[i]))) return
      const next = { deps }; slots[index] = next
      effects.push(() => { previous?.cleanup?.(); next.cleanup = effect() })
    },
  }
  const Component = load(file, { dependencies: { react, ...dependencies },
    extraExports: exportName === 'default' ? '' : `\nexport { ${exportName} }` })[exportName]
  const render = () => {
    for (let i = 0; i < 40; i++) {
      cursor = 0; dirty = false
      const tree = Component(props)
      effects.splice(0).forEach(effect => effect())
      if (!dirty) return tree
    }
    throw new Error('Render did not settle')
  }
  let unmounted = false
  const unmount = () => {
    if (unmounted) return
    unmounted = true
    slots.forEach(slot => slot?.cleanup?.())
    if (ownsWindow) delete globalThis.window
  }
  t.after(unmount)
  return { props, render, unmount, async flush() {
    for (let i = 0; i < 5; i++) { render(); await new Promise(resolve => setImmediate(resolve)) }
    return render()
  } }
}

test('resource tab visibility gates loaders while keeping all page components mounted', t => {
  const Roster = () => null, Transfers = () => null, Organization = () => null
  const h = harness(t, './ResourceManagement.tsx', { selectedTab: 'hold' }, {
    './resourceTabs': load('./resourceTabs.ts'),
    './ResourceRosterPage': { default: Roster, __esModule: true }, './TransferIntakePage': { default: Transfers, __esModule: true },
    './OrganizationPage': { default: Organization, __esModule: true },
  })
  const page = type => nodes(h.render()).find(node => node.type === type).props
  for (const type of [Roster, Transfers, Organization]) assert.equal(page(type).active, false)
  assert.equal(page(Transfers).badgeActive, false)
  h.props.selectedTab = 'roster'
  assert.equal(page(Roster).active, true)
  assert.equal(page(Transfers).active, false)
  assert.equal(page(Transfers).badgeActive, true)
  nodes(h.render()).find(node => node.type === 'button' && node.props.children?.[0] === '전입자').props.onClick()
  assert.equal(page(Roster).active, false)
  assert.equal(page(Transfers).active, true)
  h.props.selectedTab = 'organization'
  assert.equal(page(Transfers).active, false)
  assert.equal(page(Organization).active, true)
})

test('roster pauses hidden loads, preserves filters, and refreshes saved details once without stale-person overwrites', async t => {
  const requests = []
  let delayed, delayA = false
  t.mock.method(globalThis, 'fetch', (url, init) => {
    requests.push({ url, ...init })
    if (delayA && url.includes('/A/training-hours')) return new Promise(resolve => { delayed = resolve })
    return Promise.resolve(response(url.endsWith('/persons/roster') ? [person('A'), person('B')]
      : url.endsWith('/training-hours') ? records(url.includes('/A/') ? 'A' : 'B') : []))
  })
  const Create = () => null
  const props = { active: false, revision: 0, linkedPersonId: 'A', onDataChanged() { props.revision++ } }
  const h = harness(t, './ResourceRosterPage.tsx', props, {
    '../auth/auth': { readAuth: () => null }, './rosterColumns': load('./rosterColumns.ts'),
    './personStatus': load('./personStatus.ts'), './TrainingRecordCreateDialog': { default: Create, __esModule: true },
  })
  await h.flush(); assert.equal(requests.length, 0)
  props.active = true
  let tree = await h.flush()
  const search = nodes(tree).find(node => node.props?.['aria-label'] === '성명 또는 군번 검색')
  search.props.onChange({ target: { value: 'kept filter' } })
  props.active = false; props.revision++
  const count = requests.length
  await h.flush(); assert.equal(requests.length, count)
  props.active = true
  tree = await h.flush()
  assert.ok(nodes(tree).some(node => node.type === 'input' && node.props.value === 'kept filter'))
  nodes(tree).find(node => typeof node.props?.onAddPlannedYear === 'function').props.onAddPlannedYear(3)
  const beforeSave = requests.filter(item => item.url.endsWith('/training-hours')).length
  nodes(h.render()).find(node => node.type === Create).props.onSaved()
  await h.flush()
  assert.equal(requests.filter(item => item.url.endsWith('/training-hours')).length, beforeSave + 1)
  delayA = true; props.revision++
  await h.flush()
  const oldRequest = requests.findLast(item => item.url.includes('/A/training-hours'))
  props.linkedPersonId = 'B'
  await h.flush()
  assert.equal(oldRequest.signal.aborted, true)
  delayed(response(records('A')))
  tree = await h.flush()
  const panel = nodes(tree).find(node => node.props?.currentYear === 2 && Array.isArray(node.props.records))
  assert.equal(panel.props.person.military_number, 'B')
  assert.equal(panel.props.records[0].person_id, 'B')
})

test('conflict refresh updates the current person and discards responses after leaving that detail', async t => {
  for (const change of ['current', 'selection', 'inactive', 'unmount']) await t.test(change, async t => {
    t.mock.method(globalThis, 'fetch', async url => response(url.endsWith('/persons/roster') ? [person('A'), person('B')]
      : url.endsWith('/training-hours') ? records(url.includes('/A/') ? 'A' : 'B') : []))
    let resolveRefresh, refreshSignal
    const Editor = () => null
    const props = { active: true, revision: 0, linkedPersonId: 'A', onDataChanged() {} }
    const h = harness(t, './ResourceRosterPage.tsx', props, {
      '../auth/auth': { readAuth: () => null, authenticatedFetch: (_url, init) => {
        refreshSignal = init.signal
        return new Promise(resolve => { resolveRefresh = resolve })
      } },
      './rosterColumns': load('./rosterColumns.ts'), './personStatus': load('./personStatus.ts'),
      './PersonResultEditor': { default: Editor, __esModule: true },
    })
    let tree = await h.flush()
    nodes(tree).find(node => typeof node.props?.onEditRecord === 'function').props.onEditRecord(records('A').records[0])
    const refresh = nodes(h.render()).find(node => node.type === Editor).props.onRefresh()
      .then(value => ({ value }), error => ({ error }))
    if (change === 'selection') props.linkedPersonId = 'B'
    else if (change === 'inactive') props.active = false
    else if (change === 'unmount') h.unmount()
    if (change !== 'unmount') await h.flush()
    // Even a transport that finishes after abort must not publish this result.
    const refreshed = { ...records('A'), records: [{ ...records('A').records[0], version: 2 }] }
    resolveRefresh(response(refreshed))
    const outcome = await refresh
    if (change === 'current') {
      assert.equal(refreshSignal.aborted, false)
      assert.equal(outcome.value.version, 2)
      tree = await h.flush()
      const panel = nodes(tree).find(node => node.props?.currentYear === 2 && Array.isArray(node.props.records))
      assert.equal(panel.props.records[0].version, 2)
      return
    }
    if (change === 'selection') {
      tree = await h.flush()
      const panel = nodes(tree).find(node => node.props?.currentYear === 2 && Array.isArray(node.props.records))
      assert.equal(panel.props.person.military_number, 'B')
      assert.equal(panel.props.records[0].person_id, 'B')
    }
    assert.equal(refreshSignal?.aborted, true)
    assert.equal(outcome.error?.name, 'AbortError')
  })
})

test('transfer badge loads pending only while roster is visible and full list refreshes on entry', async t => {
  const requests = [], counts = []
  t.mock.method(globalThis, 'fetch', async (url, init) => {
    requests.push({ url, ...init })
    return response([])
  })
  const h = harness(t, './TransferIntakePage.tsx', {
    active: false, badgeActive: false, revision: 0, onDataChanged() {}, onPendingCountChange: count => counts.push(count),
  })
  await h.flush(); assert.equal(requests.length, 0)
  h.props.badgeActive = true
  await h.flush(); assert.equal(requests.at(-1).url, '/api/transfers?status=pending')
  assert.deepEqual(counts, [0])
  h.props.active = true
  await h.flush(); assert.equal(requests.at(-1).url, '/api/transfers?status=all')
  h.props.active = false; h.props.badgeActive = false; h.props.revision++
  const count = requests.length
  await h.flush(); assert.equal(requests.length, count)
  h.props.active = true; h.props.badgeActive = true
  await h.flush(); assert.equal(requests.length, count + 1)
})

test('organization automatic preview, squads and tree loads stop while hidden and resume on entry', async t => {
  const requests = []
  t.mock.method(globalThis, 'fetch', async (url, init) => {
    requests.push({ url, ...init })
    return response(url.endsWith('/preview') ? { changes: [], releases: [], mixed_squads: [] } : [])
  })
  const dependencies = {
    './organizationTree': load('./organizationTree.ts'), './personStatus': load('./personStatus.ts'),
    './formation/planEdit': load('./formation/planEdit.ts'),
    './formation/formationApi': { SQUAD_CATEGORY_OPTIONS: [] },
  }
  const props = { active: false, revision: 0, onDataChanged() {} }
  const page = harness(t, './OrganizationPage.tsx', props, dependencies)
  const viewProps = { active: false, squads: [], refreshKey: '0', rosterLoading: true }
  const view = harness(t, './OrganizationPage.tsx', viewProps, dependencies, 'OrganizationView')
  await page.flush(); await view.flush(); assert.equal(requests.length, 0)
  props.active = true; viewProps.active = true
  await page.flush(); await view.flush()
  assert.deepEqual(requests.map(item => item.url).sort(), ['/api/organization', '/api/organization/year-rollover/preview', '/api/squads'])
  props.active = false; viewProps.active = false; props.revision++; viewProps.refreshKey = '1'
  await page.flush(); await view.flush(); assert.equal(requests.length, 3)
  props.active = true; viewProps.active = true
  await page.flush(); await view.flush(); assert.equal(requests.length, 6)
})
