import assert from 'node:assert/strict'
import test from 'node:test'
import { loadTypescript } from '../../../tests/support/load-typescript.mjs'

const Pdf = loadTypescript(new URL('./EvidencePdf.tsx', import.meta.url), {
  dependencies: {
    react: { useState: value => [value, () => {}], useRef: () => ({ current: null }), useEffect: () => {} },
    './classifierApi': { CLASSIFIER_BASE: '/classifier-api', pdfUrl: id => `/classifier-api/submissions/${id}/pdf` },
  },
}).default
const nodes = node => Array.isArray(node) ? node.flatMap(nodes) : node && typeof node === 'object'
  ? [node, ...nodes(node.props?.children)] : []
const item = { id: 'example', filename: 'example.pdf', extraction: { pdf: { pages: [
  { number: 1, width: 600, height: 800 }, { number: 2, width: 600, height: 800 },
] } } }
const label = { page: 1, quote: '생년월일 또는 주민등록번호', bbox: [357, 105, 438, 166] }
const value = { page: 1, quote: '1998. 8. 24.', bbox: [438, 105, 538, 166] }
const marks = tree => nodes(tree).filter(node => node.props?.className === 'review-evidence-highlight')

test('linked identity evidence paints its label and value cells once as separate boxes', () => {
  const tree = Pdf({ item, highlights: [label, value, { ...label }, { ...value }] })
  const highlights = marks(tree)
  assert.equal(highlights.length, 2)
  assert.deepEqual(highlights.map(node => node.props.title), [label.quote, value.quote])
  assert.deepEqual(highlights.map(node => node.props.style), [label, value].map(({ bbox: [x0, y0, x1, y1] }) => ({
    left: `${100 * x0 / 600}%`, top: `${100 * y0 / 800}%`,
    width: `${100 * (x1 - x0) / 600}%`, height: `${100 * (y1 - y0) / 800}%`,
  })))
})

test('text runs remain separate and the preview follows the first highlighted page', () => {
  const text = { page: 2, quote: '값', bbox: [500, 100, 550, 110] }
  const tree = Pdf({ item, highlights: [{ ...label, page: 2 }, text, label, value] })
  assert.equal(nodes(tree).find(node => node.type === 'select').props.value, 2)
  assert.equal(marks(tree).length, 2)
  assert.equal(marks(tree)[1].props.style.left, `${100 * 500 / 600}%`)
  assert.equal(marks(tree)[1].props.style.width, `${100 * 50 / 600}%`)
  assert.match(nodes(tree).find(node => node.type === 'img').props.src, /pages\/2\/image$/)
})
