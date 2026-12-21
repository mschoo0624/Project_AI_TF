import assert from 'node:assert/strict'
import test from 'node:test'
import { createElement } from 'react'
import { renderToStaticMarkup } from 'react-dom/server'
import { loadTypescript } from '../../../tests/support/load-typescript.mjs'

const load = (file, options = {}) => loadTypescript(new URL(file, import.meta.url), { stubRelativeImports: true, ...options })
const { TrainingProgressPanel, TrainingRecordsPanel } = load('./ResourceRosterPage.tsx', {
  extraExports: '\nexport { TrainingProgressPanel, TrainingRecordsPanel }',
  dependencies: {
    './TrainingHoursBar': load('./TrainingHoursBar.tsx'),
    './FormationCardDownloadButton': { default: () => null, __esModule: true },
  },
})
const record = { id: 8, version: 3, education_year: 2, training_year: 2026, scheduled_date: '2026-12-12',
  training_type: '동원훈련Ⅱ형', training_round: 1, attendance_status: '참석', training_hours: 8, notes: '확인 메모' }
const progress = [1, 2].map(service_year => ({ service_year, training_plan: [{ name: '동원훈련Ⅱ형', hours: 32 }],
  required_hours: 32, completed_hours: 8, credited_hours: 0, recognized_hours: 8, carryover_hours: 0,
  unmet_required_hours: 24, remaining_hours: 24, training_status: '훈련 미이수' }))
const props = { person: { military_number: 'SYNTHETIC', name: '합성인원' }, currentYear: 2, progress, records: [record], audit: [] }
const nodes = node => Array.isArray(node) ? node.flatMap(nodes) : node && typeof node === 'object'
  ? [node, ...nodes(node.props?.children)] : []

test('annual cards combine backend hours, round results, dates and memos without secondary tabs', () => {
  const html = renderToStaticMarkup(createElement(TrainingProgressPanel, props))
  assert.match(html, /연차별 현황/)
  assert.match(html, /2026-12-12/)
  assert.match(html, /확인 메모/)
  assert.match(html, /참석/)
  assert.doesNotMatch(html, /훈련현황 보기|role="tab"|기록 추가|삭제/)
})

test('year edit button opens entry for empty years and edits records for populated years', () => {
  const edited = []
  const tree = TrainingProgressPanel({ ...props, onEditYear: year => edited.push(year) })
  const buttons = nodes(tree).filter(node => node.props?.className === 'rm-btn rm-year-edit')
  assert.equal(buttons[0].props.disabled, undefined)
  assert.equal(buttons[0].props.children, '추가')
  assert.equal(buttons[1].props.children, '수정')
  buttons[0].props.onClick()
  buttons[1].props.onClick()
  const bars = nodes(tree).filter(node => node.props?.size === 'full')
  assert.equal(bars[0].props.onActivate, undefined)
  bars[1].props.onActivate()
  assert.deepEqual(edited, [1, 2, 2])
  assert.equal(nodes(TrainingProgressPanel(props)).some(node => node.props?.className === 'rm-btn rm-year-edit'), false)
})

test('current-year plus action targets the next service year and planned records reveal its card', () => {
  const future = { ...progress[1], service_year: 3, training_status: '훈련 예정' }
  const planned = { ...record, id: 9, education_year: 3, attendance_status: 'scheduled', training_hours: 0 }
  let addedYear
  const withNextYear = { ...props, progress: [...progress, future], onAddPlannedYear: year => { addedYear = year } }
  const tree = TrainingProgressPanel(withNextYear)
  const addButton = nodes(tree).find(node => node.props?.className === 'rm-year-add')
  assert.ok(addButton)
  addButton.props.onClick()
  assert.equal(addedYear, 3)

  const plannedProps = { ...withNextYear, records: [record, planned], onEditYear: () => {} }
  const plannedTree = TrainingProgressPanel(plannedProps)
  assert.match(renderToStaticMarkup(createElement(TrainingProgressPanel, plannedProps)), /3년차 훈련현황/)
  assert.equal(nodes(plannedTree).filter(node => node.props?.className === 'training-hours-year-card').length, 3)
  assert.equal(nodes(plannedTree).filter(node => node.props?.className === 'rm-btn rm-year-edit').length, 2)
})

test('record and planned entry offer all standard types alongside existing types', () => {
  const rounds = load('../training/trainingRounds.ts')
  const { default: TrainingRecordCreateDialog } = load('./TrainingRecordCreateDialog.tsx', {
    dependencies: {
      '../training/trainingRounds': rounds,
      '../../components/PanelDialog': { __esModule: true, default: ({ children }) => children },
    },
  })
  for (const planned of [false, true]) {
    const html = renderToStaticMarkup(createElement(TrainingRecordCreateDialog, {
      person: 'SYNTHETIC', serviceYear: 2, planned, trainingTypes: ['기존 훈련', '기본훈련'],
      onClose() {}, onSaved() {},
    }))
    const options = [...html.matchAll(/<option(?: [^>]*)?>([^<]+)<\/option>/g)].map(match => match[1])
    for (const name of ['동원훈련Ⅰ형', '동원훈련Ⅱ형', '기본훈련', '작계훈련(전·후반기)', '학생예비군', '기존 훈련']) {
      assert.equal(options.filter(option => option === name).length, 1)
    }
    assert.match(html, /<option selected="">기존 훈련<\/option>/)
  }
})

test('record edit preserves the exact record and read-only history never offers manual creation/deletion', () => {
  let edited
  const tree = TrainingRecordsPanel({ records: [record], onEdit: value => { edited = value } })
  nodes(tree).find(node => node.type === 'button').props.onClick()
  assert.equal(edited, record)
  assert.equal(nodes(TrainingRecordsPanel({ records: [record] })).some(node => node.type === 'button'), false)
})

test('correction draft retains optimistic version and separates result hours from annual obligation', () => {
  const { initialCorrection } = load('./personResultCorrection.ts', {
    dependencies: { '../../shared/http': load('../../shared/http.ts') },
  })

  test('row preview identifies the affected year and type even when only hours or timestamps changed', () => {
    const { previewRowIdentity } = load('./personResultCorrection.ts', {
      dependencies: { '../../shared/http': load('../../shared/http.ts') },
    })
    const row = { id: 8, service_year: 2, training_type: '동원훈련Ⅱ형', counted_hours: 8 }
    assert.equal(previewRowIdentity({ before: { ...row, counted_hours: 0 }, after: row }), '2년차 · 동원훈련Ⅱ형 · 기록 8')
    assert.equal(previewRowIdentity({ before: { id: 3, origin_year: 1, origin_round: 2, training_type: '기본훈련' }, after: null }),
      '1년차 · 기본훈련 · 2차 · 기록 3')
  })
  const draft = initialCorrection({ ...record, attendance_status: 'completed' })
  assert.equal(draft.entry.attendance_status, '이수')
  assert.equal(draft.entry.expected_version, 3)
  assert.equal(draft.entry.training_hours, 8)
  assert.equal(draft.entry.notes, '확인 메모')
  assert.equal('required_hours' in draft.entry, false)
})

test('error mapping uses Korean reasons, hides JSON/English and retains HTTP status', async () => {
  const { correctionReason, correctionTitle, correctionRequest } = load('./personResultCorrection.ts', {
    dependencies: {
      '../auth/auth': { authenticatedFetch: async () => new Response(JSON.stringify({
        detail: { errors: [{ education_id: 8, errors: ['연간 허용시간 초과 확인은 approver 권한이 필요합니다.'] }] },
      }), { status: 403, headers: { 'X-Request-ID': 'synthetic-request' } }) },
      '../../shared/http': load('../../shared/http.ts'),
    },
  })
  assert.equal(correctionReason('Traceback {"password":"value"}'), '')
  assert.equal(correctionReason([{ errors: ['허용시간을 초과합니다.'] }]), '허용시간을 초과합니다.')
  assert.equal(correctionReason('승인된 기록이 Education 기록에 연결되어야 합니다.'), '승인된 기록이 훈련 기록에 연결되어야 합니다.')
  await assert.rejects(correctionRequest('SYNTHETIC', 'preview', {}), error => {
    assert.equal(error.status, 403)
    assert.equal(error.requestId, 'synthetic-request')
    assert.match(error.message, /승인 담당자/)
    assert.doesNotMatch(error.message, /approver|education_id/)
    assert.equal(correctionTitle(error.status), '권한이 없습니다')
    return true
  })
})
