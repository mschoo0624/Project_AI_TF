import assert from 'node:assert/strict'
import test from 'node:test'
import { loadTypescript } from '../../../tests/support/load-typescript.mjs'
import { createElement } from 'react'
import { renderToStaticMarkup } from 'react-dom/server'

const loadComponent = (path, extraExports = '', dependencies = {}) => loadTypescript(new URL(path, import.meta.url), {
  extraExports, dependencies, stubRelativeImports: true,
})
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

test('a prior-year Type I first-round prosecution trigger remains visible', () => {
  const html = render([record({ education_year: 1, training_type: '동원훈련Ⅰ형', training_round: 1, prosecution_trigger: true })])
  assert.match(html, /무단불참 · 고발 대상/)
})

test('Type I uses the backend decision rather than inferring it from an absence', () => {
  assert.doesNotMatch(render([record({ training_type: '동원훈련Ⅰ형', training_round: 1 })]), /고발 대상/)
  assert.match(render([record({ education_year: 2, training_type: '동원훈련Ⅰ형', training_round: 1, prosecution_trigger: true })]), /무단불참 · 고발 대상/)
})

test('later completion does not hide an existing prosecution cause', () => {
  for (const training_type of ['동원훈련Ⅰ형', '동원훈련Ⅱ형']) {
    const html = render([record({ training_type, training_round: training_type === '동원훈련Ⅰ형' ? 1 : 3, prosecution_trigger: true }),
      record({ id: 2, training_type, attendance_status: 'completed', training_hours: 32 })])
    assert.match(html, /이수 · 무단불참 고발 사유 있음/)
  }
})
