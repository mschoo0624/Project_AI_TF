import assert from 'node:assert/strict'
import { readFileSync } from 'node:fs'
import test from 'node:test'
import ts from 'typescript'
import { loadTypescript } from '../../../tests/support/load-typescript.mjs'

const { outputText } = ts.transpileModule(readFileSync(new URL('./attachments.ts', import.meta.url), 'utf8'), {
  compilerOptions: { module: ts.ModuleKind.ESNext, target: ts.ScriptTarget.ES2022 },
})
const helpers = await import(`data:text/javascript;base64,${Buffer.from(outputText).toString('base64')}`)
const { attachmentFilename, attachmentLimitError, attachmentSaveBody, attachmentSignature, reconcileAttachments } = helpers
const mib = 1024 * 1024
const item = (id, filename = '증거자료.pdf') => ({ id, filename, kind: 'manual', content_type: 'application/pdf', size: 3 })

test('attachment batches reject excess count, individual size, total size and empty files atomically', () => {
  assert.match(attachmentLimitError(Array.from({ length: 20 }, () => ({ size: 1 })), [{ filename: '증거', size: 1 }]), /20개/)
  assert.match(attachmentLimitError([], [{ filename: '큰 파일', size: 10 * mib + 1 }]), /큰 파일.*10 MiB/)
  assert.match(attachmentLimitError([{ size: 45 * mib }], [{ filename: '추가', size: 6 * mib }]), /50 MiB/)
  assert.match(attachmentLimitError([], [{ filename: '빈 파일', size: 0 }]), /빈 파일.*비어/)
  assert.equal(attachmentLimitError([{ size: 40 * mib }], [{ filename: '경계값', size: 10 * mib }]), '')
})

test('saved metadata is retained while manual and formation-card files preserve their original bytes', async () => {
  const manual = { ...item('local-1', '사진.png'), content_type: 'image/png', blob: new Blob([new Uint8Array([0, 255, 9])], { type: 'image/png' }) }
  const card = { ...item('local-2', '편성카드.pdf'), kind: 'formation_card', blob: new Blob([new Uint8Array([37, 80, 68])], { type: 'application/pdf' }) }
  const body = attachmentSaveBody([{ ...item('saved-row'), persistedId: 'stored-id' }, manual, card], 7)
  assert.equal(body.get('version'), '7')
  assert.deepEqual(JSON.parse(body.get('keep_ids')), ['stored-id'])
  assert.deepEqual(JSON.parse(body.get('kinds')), ['manual', 'formation_card'])
  const files = body.getAll('files')
  assert.deepEqual(files.map(file => file.name), ['사진.png', '편성카드.pdf'])
  assert.deepEqual(new Uint8Array(await files[0].arrayBuffer()), new Uint8Array([0, 255, 9]))
  assert.deepEqual(new Uint8Array(await files[1].arrayBuffer()), new Uint8Array([37, 80, 68]))
})

test('save reconciliation handles duplicate filenames and keeps local blobs and person card identity', () => {
  const first = { ...item('local-a'), blob: new Blob(['one']) }
  const second = { ...item('local-b'), blob: new Blob(['two']), personId: 'test-person' }
  const saved = [item('server-a'), item('server-b')]
  const result = reconcileAttachments([first, second], saved)
  assert.deepEqual(result.map(value => value.persistedId), ['server-a', 'server-b'])
  assert.deepEqual(result.map(value => value.id), ['local-a', 'local-b'])
  assert.equal(result[0].blob, first.blob)
  assert.equal(result[1].blob, second.blob)
  assert.equal(result[1].personId, 'test-person')
  assert.equal(attachmentSignature(result), '["server-a","server-b"]')
  assert.notEqual(attachmentSignature(result.slice(1)), attachmentSignature(result))
  const retained = { ...item('existing-row'), persistedId: 'server-a' }
  const reordered = reconcileAttachments([first, retained], saved)
  assert.deepEqual(reordered.map(value => value.persistedId), ['server-b', 'server-a'])
})

test('missing local content and mismatched saved metadata fail without silently losing attachments', () => {
  assert.throws(() => attachmentSaveBody([item('local')], 1), /파일을 찾을 수 없습니다/)
  assert.throws(() => reconcileAttachments([item('local')], []), /목록이 일치하지 않습니다/)
})

test('download filenames remove paths, sanitize unsafe characters and keep extensions in long names', () => {
  assert.equal(attachmentFilename('C:\\fakepath\\통지서.png'), '통지서.png')
  assert.equal(attachmentFilename('../경로/첨부\u0000자료.pdf'), '첨부_자료.pdf')
  assert.equal(attachmentFilename('자료:사본?.pdf'), '자료_사본_.pdf')
  assert.equal(attachmentFilename(`${'가'.repeat(210)}.pdf`), `${'가'.repeat(196)}.pdf`)
  assert.equal(attachmentFilename(''), '첨부자료')
})

test('external attachment selection replaces the local modal and identifies the selected file without changing download or removal', () => {
  const slots = [], selected = [], downloaded = [], removed = []
  let cursor = 0
  const Viewer = () => null
  const Component = loadTypescript(new URL('./ProsecutionAttachments.tsx', import.meta.url), {
    dependencies: {
      react: {
        useRef(initial) { const index = cursor++; return slots[index] ??= { current: initial } },
        useState(initial) {
          const index = cursor++
          if (!(index in slots)) slots[index] = initial
          return [slots[index], value => { slots[index] = value }]
        },
      },
      './ProsecutionAttachmentViewer': { __esModule: true, default: Viewer },
      './ProsecutionPersonPicker': { __esModule: true, default: () => null },
      './attachments.css': {},
    },
  }).default
  const nodes = node => Array.isArray(node) ? node.flatMap(nodes) : node && typeof node === 'object'
    ? [node, ...nodes(node.props?.children)] : []
  const button = (tree, label) => nodes(tree).find(node => node.type === 'button' && node.props['aria-label'] === label)
  const modal = tree => nodes(tree).find(node => node.type === Viewer)
  const props = {
    attachments: {
      items: [item('first', '첫 자료.pdf'), item('second', '다음 자료.txt')], ready: true,
      download: id => downloaded.push(id), remove: id => removed.push(id),
    },
  }
  const render = () => { cursor = 0; return Component(props) }
  let tree = render()
  button(tree, '첫 자료.pdf 보기').props.onClick()
  tree = render()
  assert.equal(modal(tree).props.id, 'first')
  modal(tree).props.onClose()
  assert.equal(modal(render()), undefined)
  button(render(), '첫 자료.pdf 보기').props.onClick()
  assert.ok(modal(render()))

  props.onView = id => selected.push(id)
  props.selectedId = 'first'
  tree = render()
  assert.equal(modal(tree), undefined)
  assert.equal(button(tree, '첫 자료.pdf 보기').props['aria-pressed'], true)
  assert.equal(button(tree, '다음 자료.txt 보기').props['aria-pressed'], false)
  button(tree, '다음 자료.txt 보기').props.onClick()
  assert.deepEqual(selected, ['second'])
  assert.equal(modal(render()), undefined)
  props.selectedId = 'second'
  tree = render()
  assert.equal(button(tree, '첫 자료.pdf 보기').props['aria-pressed'], false)
  assert.equal(button(tree, '다음 자료.txt 보기').props['aria-pressed'], true)
  assert.equal(nodes(tree).filter(node => node.type === 'li' && node.props.className === 'prosecution-attachment-selected').length, 1)
  button(tree, '다음 자료.txt 다운로드').props.onClick()
  button(tree, '다음 자료.txt 삭제').props.onClick()
  assert.deepEqual(downloaded, ['second']); assert.deepEqual(removed, ['second'])
})
