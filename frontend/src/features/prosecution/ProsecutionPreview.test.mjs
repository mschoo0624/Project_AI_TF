import assert from 'node:assert/strict'
import test from 'node:test'
import { loadTypescript } from '../../../tests/support/load-typescript.mjs'

const helpers = loadTypescript(new URL('./draft.ts', import.meta.url))
const nodes = node => Array.isArray(node) ? node.flatMap(nodes) : node && typeof node === 'object' ? [node, ...nodes(node.props?.children)] : []
const button = (tree, label) => nodes(tree).find(node => node.type === 'button' && node.props.children === label)
const text = node => Array.isArray(node) ? node.map(text).join('') : node && typeof node === 'object' ? text(node.props?.children) : typeof node === 'string' ? node : ''

function harness() {
  const slots = [], calls = []
  let cursor = 0, changed = false, reloads = 0
  const pdf = { loading: false, error: '', url: 'blob:preview', blob: new Blob(['pdf']), reload: () => { reloads++ } }
  const react = {
    useState(initial) {
      const index = cursor++
      if (!(index in slots)) slots[index] = initial
      return [slots[index], value => { if (!Object.is(slots[index], value)) { slots[index] = value; changed = true } }]
    },
    useRef(initial) { return slots[cursor++] ??= { current: initial } },
    useEffect() { cursor++ },
  }
  const Component = loadTypescript(new URL('./ProsecutionPreview.tsx', import.meta.url), {
    stubRelativeImports: true, dependencies: {
      react, './draft': helpers, './api': { documentTime: value => value },
      './ProsecutionAttachments': { __esModule: true, default: () => null },
      './useProsecutionPdf': { __esModule: true, default: (...args) => { calls.push(args); return pdf } },
    },
  }).default
  const draft = {
    form: { ...helpers.createBlankDraft(), number: '2026-01호', name: '가상인원' }, saved: null,
    saving: false, generated: true, dirty: true, canSave: true, canPreview: true, showTemplate: false,
    mode: 'manual', attachments: { ensureInitialFormationCard() {}, ready: true }, showPreview() {},
  }
  const render = () => {
    for (let i = 0; i < 10; i++) {
      cursor = 0; changed = false
      const tree = Component({ draft, onSaved() {} })
      if (!changed) return tree
    }
    throw new Error('Preview did not settle')
  }
  return { draft, pdf, calls, render, get reloads() { return reloads } }
}

test('a committed body switches to its stored PDF even when attachments still need saving', () => {
  const h = harness()
  button(h.render(), '작성').props.onClick()
  h.render()
  assert.equal(h.calls.at(-1)[0], '/prosecution-documents/preview')
  assert.equal(h.calls.at(-1)[1].number, '2026-01호')
  h.draft.form = { ...h.draft.form, number: '2026-09호' }
  h.draft.saved = { id: 'saved-id', fields: { ...h.draft.form }, updated_at: '2026-12-17T01:00:00Z' }
  const tree = h.render()
  assert.deepEqual(h.calls.at(-1), ['/prosecution-documents/saved-id/pdf', undefined])
  assert.doesNotMatch(text(tree), /변경된 내용을 반영하려면|내용을 확인한 뒤 ‘작성’/)
  assert.equal(button(tree, '작성').props.disabled, true)
  assert.equal(button(tree, '저장').props.disabled, false)
  assert.equal(nodes(tree).find(node => node.type === 'iframe').props.title, '저장된 고발장 PDF')
})

test('saved PDF failure retries the stored GET while drafting is disabled', () => {
  const h = harness()
  h.draft.saved = { id: 'saved/id', fields: { ...h.draft.form }, updated_at: '2026-12-17T01:00:00Z' }
  h.draft.canPreview = false
  h.pdf.error = 'PDF 조회 실패'; h.pdf.url = ''; h.pdf.blob = null
  const tree = h.render()
  const retry = button(tree, '다시 불러오기')
  assert.equal(retry.props.disabled, false)
  retry.props.onClick()
  assert.equal(h.reloads, 1)
  assert.deepEqual(h.calls.at(-1), ['/prosecution-documents/saved%2Fid/pdf', undefined])
  assert.equal(button(tree, '다시 작성'), undefined)
})

test('unsaved edits retain the last authored PDF and still require writing before saving', () => {
  const h = harness()
  button(h.render(), '작성').props.onClick()
  h.render()
  const snapshot = h.calls.at(-1)[1]
  h.draft.form = { ...h.draft.form, name: '수정한 인원' }
  const tree = h.render()
  assert.equal(h.calls.at(-1)[1], snapshot)
  assert.match(text(tree), /변경된 내용을 반영하려면/)
  assert.equal(button(tree, '저장').props.disabled, true)
})
