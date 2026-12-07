import assert from 'node:assert/strict'
import { readFileSync } from 'node:fs'
import { createRequire } from 'node:module'
import test from 'node:test'
import { createElement } from 'react'
import { renderToStaticMarkup } from 'react-dom/server'
import ts from 'typescript'

const require = createRequire(import.meta.url)
function loadComponent(path, extraExports = '', dependencies = {}) {
  const source = readFileSync(new URL(path, import.meta.url), 'utf8')
    .replace(/import\.meta\.env\.[A-Z_]+/g, 'undefined') + extraExports
  const { outputText } = ts.transpileModule(source, {
    compilerOptions: { jsx: ts.JsxEmit.ReactJSX, module: ts.ModuleKind.CommonJS },
  })
  const module = { exports: {} }
  new Function('require', 'module', 'exports', outputText)(id =>
    dependencies[id] ?? (id.startsWith('.') ? {} : require(id)), module, module.exports)
  return module.exports
}
const { TrainingResultsPanel } = loadComponent('./ResourceRosterPage.tsx', '\nexport { TrainingResultsPanel }')
const record = (changes = {}) => ({ id: 1, education_year: 1, training_type: '동원훈련Ⅱ형',
  training_round: 3, attendance_status: '무단불참', training_hours: 0, prosecution_trigger: false, ...changes })
const render = records => renderToStaticMarkup(createElement(TrainingResultsPanel, {
  currentYear: 2, records, progress: [],
}))

test('a third training round alone does not create a prosecution label', () => {
  const html = render([record()])
  assert.match(html, /무단불참/)
  assert.doesNotMatch(html, /고발 대상/)
})

test('a cross-year prosecution trigger is shown even on the first round', () => {
  const html = render([record({ education_year: 2, training_round: 1, prosecution_trigger: true })])
  assert.match(html, /무단불참 · 고발 대상/)
})

test('Type I uses the backend decision rather than inferring it from an absence', () => {
  assert.doesNotMatch(render([record({ training_type: '동원훈련Ⅰ형' })]), /고발 대상/)
  assert.match(render([record({ training_type: '동원훈련Ⅰ형', prosecution_trigger: true })]), /무단불참 · 고발 대상/)
})

test('later completion does not hide an existing prosecution cause', () => {
  for (const training_type of ['동원훈련Ⅰ형', '동원훈련Ⅱ형']) {
    const html = render([record({ training_type, prosecution_trigger: true }),
      record({ id: 2, training_type, attendance_status: 'completed', training_hours: 32 })])
    assert.match(html, /이수 · 무단불참 고발 사유 있음/)
  }
})

test('missing prosecution reasons are never relabeled as training incompletion', () => {
  const Profile = loadComponent('../prosecution/ProsecutionProfile.tsx', '', {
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
  const Roster = loadComponent('../prosecution/ProsecutionRoster.tsx', '', {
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
