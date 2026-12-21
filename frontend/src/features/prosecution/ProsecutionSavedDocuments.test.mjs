import assert from 'node:assert/strict'
import test from 'node:test'
import { loadTypescript } from '../../../tests/support/load-typescript.mjs'

const nodes = node => Array.isArray(node) ? node.flatMap(nodes)
  : node && typeof node === 'object' ? [node, ...nodes(node.props?.children)] : []
const text = node => Array.isArray(node) ? node.map(text).join('')
  : node && typeof node === 'object' ? text(node.props?.children) : typeof node === 'string' ? node : ''
const button = (tree, label) => nodes(tree).find(node => node.type === 'button' && text(node) === label)
const file = (id, filename) => ({ id, filename, kind: 'manual', contentType: 'application/pdf', size: 20 })
const document = id => ({ id, version: 1, fields: { name: `인원 ${id}`, number: `2026-${id}호` }, updated_at: '2026-12-21T01:00:00Z' })

function harness(t) {
  const slots = [], effects = [], pdfPaths = [], selectionCalls = [], removalCalls = [], deletedEvents = [], hookCalls = []
  let cursor = 0, changed = false, disposed = false, deferSelection = false
  let handleRemove = async () => true
  const props = { active: true, revision: 0, focusId: '', onDeleted: () => deletedEvents.push('deleted') }
  const records = { a: document('a'), b: document('b') }
  const files = {
    a: [file('a-first', '첫 증거.pdf'), file('shared-second', '두 번째 증거.pdf'), file('a-last', '마지막 증거.pdf')],
    b: [file('b-first', '다른 문서 첫 증거.pdf'), file('shared-second', '다른 문서 두 번째 증거.pdf')],
  }
  const attachments = {
    items: [], ready: true, loading: false, loadError: '', dirty: false,
    async readFile() { throw new Error('The page delegates file reading to the attachment viewer') },
    remove(id) { attachments.items = attachments.items.filter(item => item.id !== id); attachments.dirty = true },
  }
  const state = {
    items: Object.values(records).map(item => ({ ...item, name: item.fields.name, document_number: item.fields.number, military_number: `군번-${item.id}` })),
    selectedId: '', document: null, attachments, opening: false, loading: false, busy: false, error: '', notice: '',
    select(id) {
      selectionCalls.push(id); state.selectedId = id
      if (deferSelection) { state.document = null; state.opening = true }
      else finishSelection(id)
    },
    reload() {},
    async remove(target) { removalCalls.push({ ...target }); return handleRemove(target) },
    saveAttachments() {},
  }
  function finishSelection(id = state.selectedId) {
    state.document = records[id]; state.opening = false
    attachments.items = [...files[id]]; attachments.dirty = false
  }
  const react = {
    useState(initial) {
      const index = cursor++
      if (!(index in slots)) slots[index] = typeof initial === 'function' ? initial() : initial
      return [slots[index], value => {
        if (disposed) return
        const next = typeof value === 'function' ? value(slots[index]) : value
        if (!Object.is(next, slots[index])) { slots[index] = next; changed = true }
      }]
    },
    useRef(initial) { return slots[cursor++] ??= { current: initial } },
    useEffect(effect, deps) {
      const index = cursor++, previous = slots[index]
      if (previous && deps.every((value, offset) => Object.is(value, previous.deps[offset]))) return
      const next = { deps }; slots[index] = next
      effects.push(() => { previous?.cleanup?.(); next.cleanup = effect() })
    },
  }
  const Viewer = () => null
  const AttachmentList = () => null
  const Dialog = () => null
  const Page = loadTypescript(new URL('./ProsecutionSavedDocuments.tsx', import.meta.url), { dependencies: {
    react, './api': { documentTime: value => value, errorMessage: cause => cause.message },
    '../../components/PanelDialog': { __esModule: true, default: Dialog },
    './ProsecutionAttachments': { __esModule: true, default: AttachmentList },
    './ProsecutionAttachmentViewer': { __esModule: true, default: Viewer },
    './useSavedProsecutionDocuments': { __esModule: true, default: (...args) => { hookCalls.push(args); return state } },
    './useProsecutionPdf': { __esModule: true, default: path => {
      pdfPaths.push(path)
      return { url: path ? `blob:${path}` : '', blob: path ? new Blob(['saved complaint']) : null, loading: false, error: '', reload() {} }
    } },
  } }).default
  function render() {
    for (let attempt = 0; attempt < 20; attempt++) {
      cursor = 0; changed = false
      const tree = Page(props)
      effects.splice(0).forEach(effect => effect())
      if (!changed) return tree
    }
    throw new Error('Saved document page did not settle')
  }
  t.after(() => { disposed = true; slots.forEach(slot => slot?.cleanup?.()) })
  return {
    render, props, state, attachments, pdfPaths, selectionCalls, removalCalls, deletedEvents, hookCalls, finishSelection,
    setRemoveHandler(value) { handleRemove = value },
    async flush() { for (let i = 0; i < 6; i++) { render(); await Promise.resolve() } return render() },
    deferNextSelection() { deferSelection = true },
    choose(id) {
      const button = this.rowButton(id, '열람')
      assert.ok(button, `Saved document ${id} must be selectable`)
      button.props.onClick()
      return render()
    },
    row(id, tree = render()) { return nodes(tree).find(node => node.key === id && node.props?.className?.startsWith('prosecution-saved-item')) },
    rowButton(id, action) { return nodes(this.row(id)).find(node => node.type === 'button' && node.props['aria-label']?.endsWith(`고발장 ${action}`)) },
    dialog(tree = render()) { return nodes(tree).find(node => node.type === Dialog) },
    viewer(tree = render()) { return nodes(tree).find(node => node.type === Viewer) },
    attachmentList(tree = render()) { return nodes(tree).find(node => node.type === AttachmentList) },
    complaint(tree = render()) { return nodes(tree).find(node => node.type === 'iframe' && node.props.title === '저장된 고발장 PDF') },
  }
}

test('selecting a saved document automatically opens its first attachment inline beside the complaint PDF', t => {
  const h = harness(t)
  assert.equal(h.viewer(), undefined)
  const tree = h.choose('a')
  assert.deepEqual(h.selectionCalls, ['a'])
  assert.equal(h.viewer(tree).props.id, 'a-first')
  assert.equal(h.viewer(tree).props.filename, '첫 증거.pdf')
  assert.equal(h.viewer(tree).props.inline, true)
  assert.equal(h.viewer(tree).props.readFile, h.attachments.readFile)
  assert.equal(h.attachmentList(tree).props.selectedId, 'a-first')
  assert.match(h.complaint(tree).props.src, /\/prosecution-documents\/a\/pdf#navpanes=0&view=FitH$/)
})

test('the attachment list changes only the inline file and preserves the complaint PDF', t => {
  const h = harness(t)
  h.choose('a')
  const original = h.complaint()
  h.attachmentList().props.onView('shared-second')
  const tree = h.render()
  assert.equal(h.viewer(tree).props.id, 'shared-second')
  assert.equal(h.viewer(tree).props.filename, '두 번째 증거.pdf')
  assert.equal(h.viewer(tree).props.inline, true)
  assert.equal(h.attachmentList(tree).props.selectedId, 'shared-second')
  assert.equal(h.complaint(tree).key, original.key)
  assert.equal(h.complaint(tree).props.src, original.props.src)
  assert.deepEqual([...new Set(h.pdfPaths.filter(Boolean))], ['/prosecution-documents/a/pdf'])
  assert.deepEqual(h.selectionCalls, ['a'])
})

test('deleting the selected attachment opens the first remaining file and then an empty state', t => {
  const h = harness(t)
  h.choose('a')
  const complaint = h.complaint().props.src
  h.attachmentList().props.onView('shared-second')
  h.attachmentList().props.attachments.remove('shared-second')
  assert.equal(h.viewer().props.id, 'a-first')
  assert.equal(h.attachmentList().props.selectedId, 'a-first')
  h.attachmentList().props.attachments.remove('a-first')
  assert.equal(h.viewer().props.id, 'a-last')
  h.attachmentList().props.attachments.remove('a-last')
  const tree = h.render()
  assert.equal(h.viewer(tree), undefined)
  assert.equal(h.attachmentList(tree).props.selectedId, undefined)
  assert.match(text(tree), /첨부된 파일이 없습니다\./)
  assert.equal(h.complaint(tree).props.src, complaint)
})

test('document changes hide the previous attachment during loading and select the new first file', t => {
  const h = harness(t)
  h.choose('a')
  h.attachmentList().props.onView('shared-second')
  const previousKey = h.viewer().key
  h.deferNextSelection()
  const loading = h.choose('b')
  assert.equal(h.viewer(loading), undefined)
  assert.equal(h.attachmentList(loading), undefined)
  assert.equal(h.complaint(loading), undefined)
  assert.match(text(loading), /첨부자료를 불러오는 중/)
  h.finishSelection()
  const tree = h.render()
  assert.equal(h.viewer(tree).props.id, 'b-first', 'File selection belongs to its document even when another document has the same file ID')
  assert.equal(h.viewer(tree).props.filename, '다른 문서 첫 증거.pdf')
  assert.notEqual(h.viewer(tree).key, previousKey)
  assert.equal(h.attachmentList(tree).props.selectedId, 'b-first')
  assert.match(h.complaint(tree).props.src, /\/prosecution-documents\/b\/pdf#/)
})

test('inactive saved pages unmount the attachment viewer and restore the selected file on return', t => {
  const h = harness(t)
  h.choose('a')
  h.attachmentList().props.onView('shared-second')
  const selectedKey = h.viewer().key
  h.props.active = false
  const hidden = h.render()
  assert.equal(h.viewer(hidden), undefined)
  assert.equal(h.attachmentList(hidden), undefined)
  assert.equal(h.pdfPaths.at(-1), null)
  assert.deepEqual(h.hookCalls.at(-1), [false, 0, ''])
  h.props.active = true
  const restored = h.render()
  assert.equal(h.viewer(restored).key, selectedKey)
  assert.equal(h.viewer(restored).props.id, 'shared-second')
  assert.equal(h.viewer(restored).props.inline, true)
})

test('each list row has a separate delete button that opens a warning without selecting that document', t => {
  const h = harness(t)
  h.choose('a')
  const originalPdf = h.complaint().props.src
  const originalFile = h.viewer().key
  for (const id of ['a', 'b']) {
    const row = h.row(id)
    assert.equal(row.type, 'div')
    assert.equal(row.props.onClick, undefined, 'Deleting must not bubble to an outer row selection handler')
    const select = nodes(row).find(node => node.type === 'button' && node.props['aria-label']?.endsWith('고발장 열람'))
    const remove = nodes(row).find(node => node.type === 'button' && node.props['aria-label']?.endsWith('고발장 삭제'))
    assert.ok(select)
    assert.ok(remove)
    assert.equal(nodes(select).includes(remove), false)
  }
  const preview = nodes(h.render()).find(node => node.props?.['aria-label'] === '저장된 고발장 열람')
  assert.equal(nodes(preview).some(node => node.type === 'button' && /삭제/.test(text(node))), false)
  h.rowButton('b', '삭제').props.onClick()
  const dialog = h.dialog()
  assert.equal(dialog.props.title, '고발장을 삭제하시겠습니까?')
  assert.equal(dialog.props.alert, true)
  assert.match(text(dialog), /2026-b호 · 인원 b/)
  assert.match(text(dialog), /고발장과 첨부파일이 함께 삭제/)
  assert.match(text(dialog), /복구할 수 없습니다/)
  assert.deepEqual(h.removalCalls, [])
  assert.deepEqual(h.deletedEvents, [])
  assert.deepEqual(h.selectionCalls, ['a'])
  assert.equal(h.state.selectedId, 'a')
  assert.equal(h.complaint().props.src, originalPdf)
  assert.equal(h.viewer().key, originalFile)
})

for (const action of ['cancel', 'close']) {
  test(`cancelling the deletion warning sends no deletion and preserves the open document: ${action}`, async t => {
    const h = harness(t)
    h.choose('a')
    h.rowButton('b', '삭제').props.onClick()
    const dialog = h.dialog()
    if (action === 'cancel') button(dialog, '취소').props.onClick()
    else dialog.props.onClose()
    const tree = await h.flush()
    assert.equal(h.dialog(tree), undefined)
    assert.deepEqual(h.removalCalls, [])
    assert.deepEqual(h.deletedEvents, [])
    assert.equal(h.state.selectedId, 'a')
    assert.equal(h.viewer(tree).props.id, 'a-first')
  })
}

test('confirming the selected document uses its current detail version captured when the warning opened', async t => {
  const h = harness(t)
  h.choose('a')
  h.state.document = { ...h.state.document, version: 8 }
  h.attachments.dirty = true
  h.rowButton('a', '삭제').props.onClick()
  assert.match(text(h.dialog()), /저장하지 않은 첨부 변경사항/)
  assert.deepEqual(h.removalCalls, [])
  h.state.document = { ...h.state.document, version: 9 }
  button(h.dialog(), '삭제').props.onClick()
  const tree = await h.flush()
  assert.deepEqual(h.removalCalls.map(({ id, version }) => ({ id, version })), [{ id: 'a', version: 8 }])
  assert.deepEqual(h.deletedEvents, ['deleted'])
  assert.equal(h.dialog(tree), undefined)
})

test('confirming an unopened document uses its list version without loading or switching the current document', async t => {
  const h = harness(t)
  h.choose('a')
  h.state.items = h.state.items.map(item => item.id === 'b' ? { ...item, version: 4 } : item)
  h.rowButton('b', '삭제').props.onClick()
  h.state.items = h.state.items.map(item => item.id === 'b' ? { ...item, version: 5 } : item)
  button(h.dialog(), '삭제').props.onClick()
  await h.flush()
  assert.deepEqual(h.removalCalls.map(({ id, version }) => ({ id, version })), [{ id: 'b', version: 4 }])
  assert.deepEqual(h.deletedEvents, ['deleted'])
  assert.deepEqual(h.selectionCalls, ['a'])
  assert.equal(h.state.selectedId, 'a')
  assert.deepEqual([...new Set(h.pdfPaths.filter(Boolean))], ['/prosecution-documents/a/pdf'])
})

test('a rejected deletion closes the warning and exposes the hook error without clearing the current preview', async t => {
  const h = harness(t)
  h.choose('a')
  const originalPdf = h.complaint().props.src
  h.setRemoveHandler(async () => { h.state.error = '문서 버전이 변경되었습니다. 다시 불러오세요.'; return false })
  h.rowButton('a', '삭제').props.onClick()
  button(h.dialog(), '삭제').props.onClick()
  const tree = await h.flush()
  assert.equal(h.removalCalls.length, 1)
  assert.deepEqual(h.deletedEvents, [])
  assert.equal(h.dialog(tree), undefined)
  assert.ok(nodes(tree).some(node => node.props?.role === 'alert' && /문서 버전이 변경/.test(text(node))))
  assert.equal(h.complaint(tree).props.src, originalPdf)
  assert.equal(h.viewer(tree).props.id, 'a-first')
})

test('while deletion is pending the confirm, cancel, and list actions are disabled', async t => {
  const h = harness(t)
  let finish
  h.setRemoveHandler(() => {
    h.state.busy = true
    return new Promise(resolve => { finish = resolve }).finally(() => { h.state.busy = false })
  })
  h.rowButton('b', '삭제').props.onClick()
  button(h.dialog(), '삭제').props.onClick()
  const dialog = h.dialog()
  assert.equal(button(dialog, '삭제 중…').props.disabled, true)
  assert.equal(button(dialog, '취소').props.disabled, true)
  for (const id of ['a', 'b']) {
    assert.equal(h.rowButton(id, '열람').props.disabled, true)
    assert.equal(h.rowButton(id, '삭제').props.disabled, true)
  }
  dialog.props.onClose()
  assert.ok(h.dialog(), 'Escape/close cannot dismiss a pending deletion')
  assert.equal(h.removalCalls.length, 1)
  assert.deepEqual(h.deletedEvents, [], 'The caller must not refresh until deletion succeeds')
  finish(true)
  await h.flush()
  assert.equal(h.dialog(), undefined)
  assert.deepEqual(h.deletedEvents, ['deleted'])
})

test('leaving the saved tab dismisses an unconfirmed warning without deleting on return', t => {
  const h = harness(t)
  h.rowButton('b', '삭제').props.onClick()
  assert.ok(h.dialog())
  h.props.active = false
  assert.equal(h.dialog(), undefined)
  h.props.active = true
  assert.equal(h.dialog(), undefined)
  assert.deepEqual(h.removalCalls, [])
  assert.deepEqual(h.deletedEvents, [])
})
