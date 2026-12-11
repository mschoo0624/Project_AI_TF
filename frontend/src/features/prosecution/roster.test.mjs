import assert from 'node:assert/strict'
import test from 'node:test'
import { loadTypescript } from '../../../tests/support/load-typescript.mjs'
import { createElement } from 'react'
import { renderToStaticMarkup } from 'react-dom/server'

const loadComponent = (path, extraExports = '', dependencies = {}) => loadTypescript(new URL(path, import.meta.url), {
  extraExports, dependencies, stubRelativeImports: true,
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
