import assert from 'node:assert/strict'
import test from 'node:test'
import { loadTypescript } from '../../../tests/support/load-typescript.mjs'
import { createElement } from 'react'
import { renderToStaticMarkup } from 'react-dom/server'

const loadComponent = (path, extraExports = '', dependencies = {}) => loadTypescript(new URL(path, import.meta.url), {
  extraExports, dependencies, stubRelativeImports: true,
})

test('prosecution page forwards visibility to both automatic loaders and the mounted roster', () => {
  const queries = [], drafts = [], rosters = []
  const Page = loadComponent('./ProsecutionPage.tsx', '', {
    './useProsecutionQuery': { useProsecutionQuery: (...args) => { queries.push(args); return {} } },
    './useProsecutionDraft': { __esModule: true, default: (...args) => { drafts.push(args); return { saving: false } } },
    './ProsecutionRoster': { __esModule: true, default: props => { rosters.push(props); return null } },
    './ProsecutionDraft': { __esModule: true, default: () => null },
    '../../components/WorkspaceTabs': { __esModule: true, default: () => null },
  }).default
  for (const active of [false, true]) {
    renderToStaticMarkup(createElement(Page, { revision: 7, active }))
    assert.deepEqual(queries.at(-1), ['/reservists/prosecution-targets', 7, active])
    assert.deepEqual(drafts.at(-1), [7, active])
    assert.equal(rosters.at(-1).active, active)
  }
})

test('selected prosecution profile disables its query while its page is hidden', () => {
  const queries = []
  const Profile = loadComponent('./ProsecutionProfile.tsx', '', {
    './useProsecutionQuery': { useProsecutionQuery: (...args) => {
      queries.push(args); return { data: null, loading: false, error: '' }
    } },
  }).default
  for (const active of [false, true]) {
    renderToStaticMarkup(createElement(Profile, {
      active, target: { military_number: 'TEST', name: '테스트', branch: '육군' }, onClose() {},
    }))
    assert.deepEqual(queries.at(-1), ['/reservists/TEST/training-hours', 0, active])
  }
})
test('missing prosecution reasons are never relabeled as training incompletion', () => {
  const Profile = loadComponent('./ProsecutionProfile.tsx', '', {
    './useProsecutionQuery': { useProsecutionQuery: () => ({ data: { progress: [], records: [] }, loading: false, error: '' }) },
  }).default
  const html = renderToStaticMarkup(createElement(Profile, {
    target: { name: '테스트', military_number: 'TEST', service_year: 1, branch: '육군', rank: '병장', prosecution_reason: null },
    onClose: () => {},
  }))
  assert.match(html, /고발 사유 확인 필요/)
  assert.doesNotMatch(html, /훈련 미이수/)
})

test('the prosecution roster displays the triggering absence count rather than a historic streak', () => {
  const Roster = loadComponent('./ProsecutionRoster.tsx', '', {
    './useProsecutionQuery': { useProsecutionQuery: () => ({ data: [], loading: false, error: '' }) },
    '../../components/PersonnelRosterParts': {
      RosterHeading: ({ children }) => createElement('h1', null, children),
      RosterSummary: () => null,
      RosterPagination: () => null,
    },
  }).default
  const html = renderToStaticMarkup(createElement(Roster, {
    revision: 0, onWrite: () => {}, writingDisabled: false,
    targetsQuery: { data: [{ military_number: 'TEST', name: '테스트', branch: '육군', rank: '병장',
      service_year: 2, squad_id: null, reserve_unit: '', target_years: [2],
      prosecution_reason: '동원훈련Ⅱ형 무단불참 3회', prosecution_absence_count: 3,
      consecutive_unexcused_absences: 99 }], loading: false, error: '' },
  }))
  assert.match(html, /고발 근거 무단불참/)
  assert.match(html, /3회/)
  assert.doesNotMatch(html, /99회|연속 무단불참/)
})
