import assert from 'node:assert/strict'
import test from 'node:test'
import { createRequire } from 'node:module'
import { loadTypescript } from '../../../tests/support/load-typescript.mjs'

const require = createRequire(import.meta.url)
const history = loadTypescript(new URL('./decisionHistory.ts', import.meta.url))
const snapshot = (overrides = {}) => ({ status: 'approved', note: '최초 의견', decided_at: '2026-01-01T00:00:00Z',
  approved_at: '2026-01-01T00:00:00Z', revoked_at: null,
  scope: { start_date: '2026-05-01', end_date: '2026-05-03', education_record_id: 12, training_year: 2026 },
  review_checks: { identity: true, dates: true }, ...overrides })
const reviewItems = [{ id: 'identity', label: '본인확인', fields: [] }, { id: 'dates', label: '훈련 날짜', fields: [] }]

test('public-service history distinguishes an ongoing hold from a missing date', () => {
  const entry = { action: 'initial', after: snapshot({ scope: { start_date: '2021-03-01', end_date: null } }) }
  assert.equal(history.decisionHistoryRows(entry, reviewItems, 'statutory.firefighter')
    .find(row => row.label === '적용 종료일').after, '보류사유 해소일까지')
  assert.equal(history.decisionHistoryRows(entry, reviewItems, 'postponement.illness')
    .some(row => row.label === '적용 종료일'), false)
})
const submission = (overrides = {}) => ({ id: 'qwen_done', status: 'approved', military_number: '22-123', applicant_name: '대상자',
  review_revision: 7, review_checks: { identity: true }, review_items: reviewItems, analysis_state: 'completed',
  note: '처음 비고', extraction: { fields: {} }, application_type: 'postponement.illness', reason_category: '질병',
  decision_history: [{ action: 'initial', at: '2026-01-01T00:00:00Z', actor: null, reason: null, before: null, after: snapshot() }], ...overrides })

test('history presents only changed content and retains both old and new values', () => {
  const before = snapshot()
  const after = snapshot({ status: 'declined', note: '기간 불일치', scope: null, review_checks: { identity: true, dates: false } })
  const entry = { action: 'correction', before, after }
  const rows = history.decisionHistoryRows(entry, reviewItems)
  assert.deepEqual(rows.find(row => row.label === '처리 결과'), { label: '처리 결과', before: '승인', after: '반려' })
  assert.deepEqual(rows.find(row => row.label === '비고'), { label: '비고', before: '최초 의견', after: '기간 불일치' })
  assert.deepEqual(rows.find(row => row.label === '확인 항목'), { label: '확인 항목', before: '본인확인, 훈련 날짜', after: '본인확인' })
  assert.deepEqual(history.decisionHistoryRows({ before, after: structuredClone(before) }, reviewItems), [])
  assert.equal(before.scope.end_date, '2026-05-03')
})

test('initial history shows known original content without inventing missing dates or an actor', () => {
  const entry = { action: 'initial', at: null, actor: null, legacy: true, before: null,
    after: snapshot({ status: 'declined', scope: null, decided_at: null, approved_at: null }) }
  const rows = history.decisionHistoryRows(entry, reviewItems)
  assert.equal(rows.some(row => row.label === '적용 시작일'), false)
  assert.equal(rows.find(row => row.label === '처리 결과').after, '반려')
  assert.equal(entry.at, null)
  assert.equal(entry.actor, null)
  const original = history.decisionHistoryRows({ action: 'initial', before: snapshot({ status: 'pending' }), after: snapshot() }, reviewItems)
  assert.equal(original.find(row => row.label === '확인 항목').after, '본인확인, 훈련 날짜')
  assert.equal(original.find(row => row.label === '적용 종료일').after, '2026-05-03')
})

function nodes(node) {
  if (Array.isArray(node)) return node.flatMap(nodes)
  return node && typeof node === 'object' ? [node, ...nodes(node.props?.children)] : []
}
function text(node) {
  if (typeof node === 'string' || typeof node === 'number') return String(node)
  if (Array.isArray(node)) return node.map(text).join('')
  return text(node?.props?.children ?? '')
}
function harness(file, dependencies = {}) {
  let cursor = 0
  const slots = []
  const Component = loadTypescript(new URL(file, import.meta.url), { stubRelativeImports: true, dependencies: {
    react: { ...require('react'), useEffect() {}, useState(initial) {
      const index = cursor++
      if (!(index in slots)) slots[index] = typeof initial === 'function' ? initial() : initial
      return [slots[index], value => { slots[index] = typeof value === 'function' ? value(slots[index]) : value }]
    } }, ...dependencies,
  } }).default
  return props => { cursor = 0; return Component(props) }
}
const scopes = loadTypescript(new URL('./classifierApi.ts', import.meta.url), { stubRelativeImports: true })
const classifier = { analysisComplete: item => item.analysis_state === 'completed', formatApprovalTime: value => value ?? '기록 없음', submissionDates: item => item.received_on,
  allowsOngoingHold: scopes.allowsOngoingHold, validApprovalScope: scopes.validApprovalScope }

test('completed editing keeps the opened revision during polling; cancel shows the latest result without saving', () => {
  function Editor() {}
  const render = harness('./DecisionResultPanel.tsx', { './classifierApi': classifier, './decisionHistory': history,
    './EvidenceReviewPanel': { default: Editor, __esModule: true } })
  let refreshed = 0
  const original = submission()
  const props = { submission: original, loading: false, onRefresh: () => { refreshed++ }, onHighlight() {}, onOpenAnalysis() {} }
  nodes(render(props)).find(node => node.type === 'button' && text(node) === '결과 수정').props.onClick()
  props.submission = submission({ review_revision: 8, status: 'declined', note: '다른 담당자 수정' })
  const editor = nodes(render(props)).find(node => node.type === Editor)
  assert.equal(editor.props.submission, original)
  props.active = false
  assert.equal(nodes(render(props)).find(node => node.type === Editor).props.active, false)
  props.active = true
  assert.equal(nodes(render(props)).find(node => node.type === Editor).props.active, true)
  editor.props.onCancel()
  const result = render(props)
  assert.match(text(result), /다른 담당자 수정/)
  assert.ok(!nodes(result).some(node => node.type === Editor))
  assert.equal(refreshed, 1)
})

test('completed editor waits for current details and displays a saved correction while summary catches up', () => {
  function Editor() {}
  const render = harness('./DecisionResultPanel.tsx', { './classifierApi': classifier, './decisionHistory': history,
    './EvidenceReviewPanel': { default: Editor, __esModule: true } })
  const props = { submission: submission(), loading: true, onRefresh() {}, onHighlight() {}, onOpenAnalysis() {} }
  assert.equal(nodes(render(props)).find(node => node.type === 'button').props.disabled, true)
  props.loading = false
  props.error = '상세 조회 실패'
  assert.equal(nodes(render(props)).find(node => node.type === 'button').props.disabled, true)
  props.error = ''
  nodes(render(props)).find(node => node.type === 'button').props.onClick()
  nodes(render(props)).find(node => node.type === Editor).props.onCorrected(submission({ status: 'declined', note: '저장된 수정', review_revision: 8 }))
  assert.match(text(render(props)), /저장된 수정/)
  assert.ok(!nodes(render(props)).some(node => node.type === Editor))
})

test('correction checklist edits stay local and cancelled forms issue no writes', () => {
  const writes = []
  const render = harness('./EvidenceReviewPanel.tsx', { './classifierApi': { ...classifier, request: (...args) => writes.push(args), fieldValue: () => '—' } })
  let cancelled = false
  const original = submission()
  const props = { submission: original, onHighlight() {}, onDone() {}, onOpenAnalysis() {}, onCorrected() {}, onCancel: () => { cancelled = true } }
  nodes(render(props)).find(node => node.type === 'input' && node.props.type === 'checkbox').props.onChange({ target: { checked: false } })
  assert.equal(nodes(render(props)).find(node => node.type === 'input' && node.props.type === 'checkbox').props.checked, false)
  assert.equal(original.review_checks.identity, true)
  nodes(render(props)).find(node => node.type === 'button' && text(node) === '취소').props.onClick()
  assert.equal(cancelled, true)
  assert.deepEqual(writes, [])
})

test('a revoked result requires an explicit new decision before saving', () => {
  const render = harness('./EvidenceReviewPanel.tsx', { './classifierApi': { ...classifier, fieldValue: () => '—' } })
  const tree = render({ submission: submission({ status: 'revoked' }), onHighlight() {}, onDone() {}, onOpenAnalysis() {}, onCorrected() {}, onCancel() {} })
  const radios = nodes(tree).filter(node => node.type === 'input' && node.props.type === 'radio')
  assert.equal(radios.length, 2)
  assert.ok(radios.every(node => !node.props.checked))
  assert.equal(nodes(tree).find(node => node.type === 'button' && text(node) === '수정 저장').props.disabled, true)
})
