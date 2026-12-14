import assert from 'node:assert/strict'
import { readFileSync } from 'node:fs'
import { createRequire } from 'node:module'
import test from 'node:test'
import React from 'react'
import { renderToStaticMarkup } from 'react-dom/server'
import ts from 'typescript'

const require = createRequire(import.meta.url)
function load(file, overrides = {}) {
  const code = ts.transpileModule(readFileSync(new URL(file, import.meta.url), 'utf8'), {
    compilerOptions: { module: ts.ModuleKind.CommonJS, target: ts.ScriptTarget.ES2022, jsx: ts.JsxEmit.ReactJSX },
  }).outputText
  const module = { exports: {} }
  new Function('require', 'module', 'exports', code)(name => name in overrides ? overrides[name] : require(name), module, module.exports)
  return module.exports
}
const helpers = load('./digital.ts')
const DigitalEditor = load('./WorkLogDigitalEditor.tsx', {
  './WorkLogPopulationTable': load('./WorkLogPopulationTable.tsx'),
}).default
const digital = () => ({ schema_version: 1, sections: [
  { key: 'resource_status', title: '자원현황', rows: [{ id: 'r1', item: '육군 / 병장', content: '12명' }] },
  { key: 'references', title: '주요참고사항', rows: [] },
] })
const detail = (version = 1) => ({
  date: '2026-12-08', digital: digital(), notes: '', version, last_event_id: 2, status: 'draft',
  permissions: { can_edit: true, can_approve: true }, revisions: [], events: [], has_unconfirmed_changes: true,
})

test('editing, adding and deleting rows preserves the source snapshot and empty fields', () => {
  const original = digital()
  const changed = helpers.updateDigitalRow(original, 'resource_status', 'r1', 'content', '')
  assert.equal(changed.sections[0].rows[0].content, '')
  assert.equal(original.sections[0].rows[0].content, '12명')
  const added = helpers.addDigitalRow(changed, 'references', 'manual-row')
  assert.deepEqual(added.sections[1].rows[0], { id: 'manual-row', item: '', content: '' })
  assert.equal(helpers.removeDigitalRow(added, 'resource_status', 'r1').sections[0].rows.length, 0)
  const full = { ...original, sections: [{ ...original.sections[0], rows: Array.from({ length: 300 }, (_, index) => ({ id: `row-${index}`, item: '', content: '' })) }] }
  assert.equal(helpers.addDigitalRow(full, 'resource_status', 'overflow').sections[0].rows.length, 300)
})

test('polling preserves edited content and its expected version, while clean forms follow new records', () => {
  const base = helpers.editorFrom(detail())
  const edited = { ...base, digital: helpers.updateDigitalRow(base.digital, 'resource_status', 'r1', 'content', '직접 정정') }
  const incoming = { ...detail(2), notes: '서버에서 추가' }
  const received = helpers.receiveWorkLog(edited, incoming)
  assert.equal(received.detail.version, 1)
  assert.equal(received.digital.sections[0].rows[0].content, '직접 정정')
  assert.equal(received.remote, incoming)
  assert.equal(helpers.receiveWorkLog(base, incoming).detail.version, 2)
  const permissionsChanged = helpers.receiveWorkLog(edited, { ...detail(), permissions: { can_edit: false, can_approve: false } })
  assert.equal(permissionsChanged.detail.permissions.can_edit, false)
  assert.equal(permissionsChanged.digital.sections[0].rows[0].content, '직접 정정')
})

test('digital document limits count Korean UTF-8 bytes rather than characters', () => {
  assert.equal(helpers.digitalSizeError(digital()), '')
  const document = digital()
  document.sections[0].rows[0].item = '가'.repeat(201)
  assert.match(helpers.digitalSizeError(document), /200자/)
  document.sections[0].rows = Array.from({ length: 30 }, (_, index) => ({ id: `${index}`, item: '', content: '가'.repeat(6000) }))
  assert.match(helpers.digitalSizeError(document), /500 KiB/)
})

test('approved digital tables expose stored content without editable controls', () => {
  const props = { digital: digital(), onChange() {}, onAdd() {}, onRemove() {} }
  const editable = renderToStaticMarkup(React.createElement(DigitalEditor, { ...props, readOnly: false }))
  assert.match(editable, /내역 수정/)
  assert.match(editable, /role="tab"[^>]+aria-selected="true"[^>]*>자원현황/)
  assert.match(editable, /role="tab"[^>]+aria-selected="false"[^>]*>주요참고사항/)
  const locked = renderToStaticMarkup(React.createElement(DigitalEditor, { ...props, readOnly: true }))
  assert.match(locked, /육군 \/ 병장/)
  assert.match(locked, /12명/)
  assert.doesNotMatch(locked, /textarea|내역 수정|행 추가|행 삭제/)
})

test('population tables sum counts by branch and retain free text outside the totals', () => {
  const rows = [
    { id: 'a', item: '육군 · 병장', content: '12명' },
    { id: 'b', item: '해군 · 병장', content: '3명' },
    { id: 'c', item: '육군 · 중사', content: '2명' },
    { id: 'd', item: '참고', content: '추가 확인 중' },
  ]
  const render = key => renderToStaticMarkup(React.createElement(DigitalEditor, {
    digital: { sections: [{ key, title: '현황', rows }] }, readOnly: true,
  }))
  const status = render('resource_status')
  assert.match(status, /병장<\/th><td>12<\/td><td>3<\/td><td>15<\/td>/)
  assert.match(status, /<tfoot>.*<td>14<\/td><td>3<\/td><td>17<\/td>/)
  assert.match(status, /추가 확인 중/)
  assert.doesNotMatch(render('unavailable'), /<tfoot>/)
})

test('a remotely approved record displays approved digital content and its matching PDF, never unsaved edits', () => {
  const local = helpers.editorFrom(detail())
  local.digital = helpers.updateDigitalRow(local.digital, 'resource_status', 'r1', 'content', '미저장 로컬 내용')
  const approved = { ...detail(3), status: 'approved', approved_revision: 2, approved_at: '2026-12-08T03:00:00Z', approved_by: '결재자',
    notes: '확정 비고', digital: helpers.updateDigitalRow(digital(), 'resource_status', 'r1', 'content', '결재된 내용'), permissions: { can_edit: false, can_approve: true } }
  const state = {
    selectedDate: approved.date, today: approved.date, index: [], editor: { ...local, remote: approved }, detail: local.detail, current: approved,
    busy: null, dirty: true, stale: true, approved: true, canEdit: false, canSave: false, canApprove: false, refreshKey: 0,
    loadingError: '', actionError: '', message: '', limitError: '', reload() {}, selectDate() {}, changeRow() {}, addRow() {}, removeRow() {}, changeNotes() {},
  }
  const Management = load('./WorkLogManagement.tsx', {
    './api': { displayDate: value => value, displayTimestamp: value => value },
    './useWorkLogEditor': { __esModule: true, default: () => state },
    './WorkLogDigitalEditor': { __esModule: true, default: DigitalEditor },
    './WorkLogPdfView': { __esModule: true, default: ({ path }) => React.createElement('div', { 'data-pdf-path': path }) },
    './WorkLogPreview': { __esModule: true, default: () => { throw new Error('Approved records must use their stored PDF') } },
    './WorkLogManagement.css': {},
  }).default
  const html = renderToStaticMarkup(React.createElement(Management))
  assert.match(html, /결재된 내용/)
  assert.match(html, /확정 비고/)
  assert.doesNotMatch(html, /미저장 로컬 내용|textarea/)
  assert.match(html, /data-pdf-path="\/2026-12-08\/revisions\/2\/pdf"/)
})
