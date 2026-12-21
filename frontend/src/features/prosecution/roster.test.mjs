import assert from 'node:assert/strict'
import test from 'node:test'
import { loadTypescript } from '../../../tests/support/load-typescript.mjs'
import { createElement } from 'react'
import { renderToStaticMarkup } from 'react-dom/server'

const loadComponent = (path, extraExports = '', dependencies = {}) => loadTypescript(new URL(path, import.meta.url), {
  extraExports, dependencies, stubRelativeImports: true,
})

test('prosecution page forwards visibility to target and saved-document queries and the mounted roster', () => {
  const queries = [], drafts = [], rosters = [], savedTabs = []
  const Page = loadComponent('./ProsecutionPage.tsx', '', {
    './useProsecutionQuery': { useProsecutionQuery: (...args) => { queries.push(args); return {} } },
    './useProsecutionDraft': { __esModule: true, default: (...args) => { drafts.push(args); return { saving: false } } },
    './ProsecutionRoster': { __esModule: true, default: props => { rosters.push(props); return null } },
    './ProsecutionDraft': { __esModule: true, default: () => null },
    './ProsecutionSavedDocuments': { __esModule: true, default: props => { savedTabs.push(props); return null } },
    '../../components/WorkspaceTabs': { __esModule: true, default: () => null },
  }).default
  for (const active of [false, true]) {
    renderToStaticMarkup(createElement(Page, { revision: 7, active }))
    assert.deepEqual(queries.slice(-2), [['/reservists/prosecution-targets', 7, active], ['/prosecution-documents', 7, active]])
    assert.deepEqual(drafts.at(-1), [7, active])
    assert.equal(rosters.at(-1).active, active)
    assert.ok(rosters.at(-1).savedDocumentsQuery)
    assert.equal(savedTabs.at(-1).active, false)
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
    savedDocumentsQuery: { data: [], loading: false, error: '', reload() {} },
    targetsQuery: { data: [{ military_number: 'TEST', name: '테스트', branch: '육군', rank: '병장',
      service_year: 2, squad_id: null, reserve_unit: '', target_years: [2],
      prosecution_reason: '동원훈련Ⅱ형 무단불참 3회', prosecution_absence_count: 3,
      consecutive_unexcused_absences: 99 }], loading: false, error: '' },
  }))
  assert.match(html, /고발 근거 무단불참/)
  assert.match(html, /3회/)
  assert.doesNotMatch(html, /99회|연속 무단불참/)
})

const target = (military_number, name = military_number) => ({
  military_number, name, branch: '육군', rank: '병장', service_year: 2, squad_id: null,
  reserve_unit: '', target_years: [2], prosecution_reason: '동원훈련Ⅰ형 무단불참', prosecution_absence_count: 1,
})
const nodes = node => Array.isArray(node) ? node.flatMap(nodes) : node && typeof node === 'object'
  ? [node, ...nodes(node.props?.children)] : []
const writeButtons = tree => nodes(tree).filter(node => node.type === 'button' && node.props.className?.includes('rm-prosecution-write'))
function rosterTree({ data = [], loading = false, error = '', reload = () => {}, targets = [target('TEST')], onWrite = () => {}, writingDisabled = false } = {}) {
  const Roster = loadComponent('./ProsecutionRoster.tsx', '', {
    react: { useState: initial => [initial, () => {}], useMemo: calculate => calculate() },
    './useProsecutionQuery': { useProsecutionQuery: () => ({ data: [], loading: false, error: '' }) },
    '../../components/PersonnelRosterParts': { RosterHeading: () => null, RosterSummary: () => null, RosterPagination: () => null },
  }).default
  return Roster({ revision: 0, targetsQuery: { data: targets, loading: false, error: '' },
    savedDocumentsQuery: { data, loading, error, reload }, onWrite, writingDisabled })
}

test('saved manual and linked documents match exact trimmed military numbers without matching names or unrelated identifiers', () => {
  const tree = rosterTree({
    targets: [target('MANUAL'), target('LINKED'), target('LEGACY'), target('NEW', '동명이인'), target('23-001')],
    data: [
      { id: 'manual', mode: 'manual', military_number: ' MANUAL ', person_id: null },
      { id: 'linked', military_number: 'LINKED', person_id: 'unrelated' },
      { id: 'legacy', military_number: ' ', person_id: ' LEGACY ' },
      { id: 'same-name', military_number: 'DIFFERENT', name: '동명이인', person_id: null },
      { id: 'different-number', military_number: '23001', person_id: null },
      { id: 'blank', military_number: '', person_id: null },
    ],
  })
  const buttons = writeButtons(tree)
  assert.deepEqual(buttons.map(button => button.props.children), ['고발장 재작성', '고발장 재작성', '고발장 재작성', '고발장 작성', '고발장 작성'])
  assert.deepEqual(buttons.map(button => button.props.className.includes('rm-btn-primary')), [false, false, false, true, true])
  assert.equal(buttons[0].props['aria-label'], 'MANUAL 고발장 재작성')
  assert.ok(buttons.every(button => button.props.disabled === false))
})

test('rewrite uses the same person draft action and stops row selection while an empty saved list keeps the blue write action', () => {
  const writes = []
  const rewrite = writeButtons(rosterTree({ data: [{ military_number: 'TEST' }], onWrite: id => writes.push(id) }))[0]
  let stopped = 0
  rewrite.props.onClick({ stopPropagation() { stopped++ } })
  rewrite.props.onKeyDown({ stopPropagation() { stopped++ } })
  assert.deepEqual(writes, ['TEST']); assert.equal(stopped, 2)
  const initial = writeButtons(rosterTree())[0]
  assert.equal(initial.props.children, '고발장 작성')
  assert.equal(initial.props['aria-label'], 'TEST 고발장 작성')
  assert.ok(initial.props.className.includes('rm-btn-primary')); assert.equal(initial.props.disabled, false)
  assert.equal(writeButtons(rosterTree({ data: [{ military_number: 'TEST' }], writingDisabled: true }))[0].props.disabled, true)
})

test('unresolved and loading saved-document queries do not expose an enabled unwritten action', () => {
  for (const query of [{ data: null }, { data: [], loading: true }, { data: [{ military_number: 'TEST' }], loading: true }]) {
    const tree = rosterTree(query), action = writeButtons(tree)[0]
    assert.equal(action.props.disabled, true)
    assert.equal(action.props.children, '확인 중…')
    assert.equal(action.props.className.includes('rm-btn-primary'), false)
    assert.ok(nodes(tree).some(node => node.props?.role === 'status'))
  }
})

test('failed saved-document lookup leaves writing disabled and offers a working retry', () => {
  let retries = 0
  const tree = rosterTree({ data: null, error: '일시적인 연결 오류', reload: () => { retries++ } })
  const action = writeButtons(tree)[0]
  assert.equal(action.props.disabled, true); assert.equal(action.props.children, '확인 필요')
  assert.equal(action.props.className.includes('rm-btn-primary'), false)
  assert.ok(nodes(tree).some(node => node.props?.role === 'alert'))
  const retry = nodes(tree).find(node => node.type === 'button' && node.props.children === '다시 불러오기')
  retry.props.onClick(); assert.equal(retries, 1)
})
