import assert from 'node:assert/strict'
import test from 'node:test'

import { loadTypescript } from '../../../tests/support/load-typescript.mjs'

const previewHelpers = loadTypescript(new URL('./attachmentPreview.ts', import.meta.url))
const nodes = node => Array.isArray(node) ? node.flatMap(nodes) : node && typeof node === 'object'
  ? [node, ...nodes(node.props?.children)] : []
const find = (tree, type) => nodes(tree).find(node => node.type === type)
const button = (tree, label) => nodes(tree).find(node => node.type === 'button' && node.props.children === label)
const pdf = () => new Blob(['%PDF-1.7\noriginal bytes'], { type: 'application/octet-stream' })
const tick = () => new Promise(resolve => setImmediate(resolve))

function harness(t, preview = previewHelpers.attachmentPreview) {
  const slots = [], effects = [], calls = [], created = [], revoked = []
  let cursor = 0, unmounted = false, lateUpdates = 0, closeCalls = 0, portalCalls = 0
  const element = { opens: 0, closes: 0, showModal() { this.opens++ }, close() { this.closes++ } }
  class Trigger {
    isConnected = true
    focused = 0
    focus() { this.focused++ }
  }
  const trigger = new Trigger(), body = {}
  const previousDocument = Object.getOwnPropertyDescriptor(globalThis, 'document')
  const previousElement = Object.getOwnPropertyDescriptor(globalThis, 'HTMLElement')
  Object.defineProperty(globalThis, 'document', { configurable: true, value: { activeElement: trigger, body } })
  Object.defineProperty(globalThis, 'HTMLElement', { configurable: true, value: Trigger })
  t.mock.method(URL, 'createObjectURL', blob => {
    const url = `blob:attachment-${created.length + 1}`
    created.push({ blob, url }); return url
  })
  t.mock.method(URL, 'revokeObjectURL', url => revoked.push(url))
  const react = {
    useState(initial) {
      const index = cursor++
      if (!(index in slots)) slots[index] = initial
      return [slots[index], value => {
        if (unmounted) { lateUpdates++; return }
        slots[index] = typeof value === 'function' ? value(slots[index]) : value
      }]
    },
    useRef(initial) { const index = cursor++; return slots[index] ??= { current: initial } },
    useEffect(effect, deps) {
      const index = cursor++, previous = slots[index]
      if (previous && deps.every((value, i) => Object.is(value, previous.deps[i]))) return
      const next = { deps }; slots[index] = next
      effects.push(() => { previous?.cleanup?.(); next.cleanup = effect() })
    },
  }
  const Component = loadTypescript(new URL('./ProsecutionAttachmentViewer.tsx', import.meta.url), {
    dependencies: {
      react,
      'react-dom': { createPortal: (tree, container) => { portalCalls++; assert.equal(container, body); return tree } },
      './api': { errorMessage: cause => cause.message },
      './attachmentPreview': { attachmentPreview: preview },
    },
  }).default
  const unmount = () => {
    if (unmounted) return
    unmounted = true
    slots.forEach(slot => slot?.cleanup?.())
  }
  const props = {
    id: 'first', filename: '증거자료.pdf',
    readFile: (id, signal) => new Promise((resolve, reject) => calls.push({ id, signal, resolve, reject })),
    onClose: () => { closeCalls++; unmount() },
  }
  const render = () => {
    assert.equal(unmounted, false)
    cursor = 0
    const tree = Component(props)
    const dialog = find(tree, 'dialog')
    if (dialog) dialog.props.ref.current = element
    effects.splice(0).forEach(effect => effect())
    return tree
  }
  t.after(() => {
    unmount()
    if (previousDocument) Object.defineProperty(globalThis, 'document', previousDocument)
    else delete globalThis.document
    if (previousElement) Object.defineProperty(globalThis, 'HTMLElement', previousElement)
    else delete globalThis.HTMLElement
  })
  return {
    props, render, unmount, calls, created, revoked, element, trigger,
    get lateUpdates() { return lateUpdates }, get closeCalls() { return closeCalls },
    get portalCalls() { return portalCalls },
    async settle() { for (let i = 0; i < 4; i++) await tick(); return render() },
  }
}

test('a displayed PDF downloads the same URL and Escape closes, aborts, revokes, and restores focus', async t => {
  const h = harness(t)
  assert.equal(find(h.render(), 'iframe'), undefined)
  assert.equal(h.element.opens, 1)
  h.calls[0].resolve(pdf())
  const tree = await h.settle()
  assert.equal(h.created[0].blob.type, 'application/pdf')
  assert.equal(find(tree, 'iframe').props.src, `${h.created[0].url}#toolbar=0&navpanes=0&view=FitH`)
  assert.equal(find(tree, 'a').props.href, h.created[0].url)
  assert.equal(find(tree, 'a').props.download, h.props.filename)
  let prevented = 0, stopped = 0
  find(tree, 'dialog').props.onCancel({ preventDefault() { prevented++ }, stopPropagation() { stopped++ } })
  assert.equal(prevented, 1); assert.equal(stopped, 1); assert.equal(h.closeCalls, 1)
  assert.equal(h.calls[0].signal.aborted, true)
  assert.deepEqual(h.revoked, [h.created[0].url])
  assert.equal(h.element.closes, 1); assert.equal(h.trigger.focused, 1)
  h.unmount()
  assert.equal(h.revoked.length, 1)
})

test('closing during file classification ignores its late completion without creating a URL', async t => {
  let finishPreview, previewCalls = 0
  const h = harness(t, () => { previewCalls++; return new Promise(resolve => { finishPreview = resolve }) })
  h.render(); h.calls[0].resolve(pdf())
  const tree = await h.settle()
  assert.equal(previewCalls, 1)
  button(tree, '닫기').props.onClick()
  assert.equal(h.calls[0].signal.aborted, true)
  finishPreview({ kind: 'pdf', blob: pdf() })
  await tick()
  assert.deepEqual(h.created, []); assert.deepEqual(h.revoked, [])
  assert.equal(h.lateUpdates, 0)
})

test('a newer attachment wins when an aborted earlier request eventually returns', async t => {
  const h = harness(t)
  h.render()
  h.props.id = 'second'; h.props.filename = '새 문서.pdf'; h.render()
  assert.equal(h.calls[0].signal.aborted, true)
  assert.equal(h.calls[1].id, 'second')
  h.calls[1].resolve(pdf())
  const currentUrl = find(await h.settle(), 'iframe').props.src
  h.calls[0].resolve(new Blob(['<html>old</html>'], { type: 'text/html' }))
  const tree = await h.settle()
  assert.equal(find(tree, 'iframe').props.src, currentUrl)
  assert.equal(find(tree, 'a').props.download, '새 문서.pdf')
  assert.equal(h.created.length, 1)
  h.unmount()
  assert.deepEqual(h.revoked, [h.created[0].url])
})

test('failed reads and broken images allow retry and clean up the replaced object URL', async t => {
  const h = harness(t)
  h.render(); h.calls[0].reject(new Error('일시적인 읽기 오류'))
  let tree = await h.settle()
  assert.ok(nodes(tree).some(node => node.props?.role === 'alert'))
  assert.equal(find(tree, 'a'), undefined)
  button(tree, '다시 불러오기').props.onClick(); h.render()
  assert.equal(h.calls[0].signal.aborted, true)
  h.calls[1].resolve(new Blob([new Uint8Array([0x89, 0x50, 0x4e, 0x47, 0x0d, 0x0a, 0x1a, 0x0a])]))
  tree = await h.settle()
  find(tree, 'img').props.onError()
  tree = h.render()
  assert.equal(find(tree, 'a').props.href, h.created[0].url)
  button(tree, '다시 불러오기').props.onClick(); h.render()
  assert.equal(h.calls[1].signal.aborted, true)
  assert.deepEqual(h.revoked, [h.created[0].url])
  h.calls[2].resolve(pdf())
  tree = await h.settle()
  assert.ok(find(tree, 'iframe'))
  assert.equal(nodes(tree).some(node => node.props?.role === 'alert'), false)
  h.unmount()
  assert.deepEqual(h.revoked, h.created.map(item => item.url))
})

test('text stays in pre and unsupported HTML stays download-only with no embedded viewer', async t => {
  const h = harness(t)
  const markup = '<script>alert("text only")</script>'
  h.props.filename = '메모.txt'; h.render()
  const textBlob = new Blob([markup], { type: 'text/plain' })
  h.calls[0].resolve(textBlob)
  let tree = await h.settle()
  assert.equal(find(tree, 'pre').props.children, markup)
  assert.equal(find(tree, 'pre').props.dangerouslySetInnerHTML, undefined)
  assert.equal(find(tree, 'iframe'), undefined); assert.equal(find(tree, 'img'), undefined)
  assert.equal(h.created[0].blob, textBlob)
  h.props.id = 'html'; h.props.filename = 'document.html'; h.render()
  const htmlBlob = new Blob([markup], { type: 'text/html' })
  h.calls[1].resolve(htmlBlob)
  tree = await h.settle()
  assert.equal(find(tree, 'iframe'), undefined); assert.equal(find(tree, 'img'), undefined)
  assert.equal(find(tree, 'pre'), undefined)
  assert.equal(find(tree, 'a').props.href, h.created[1].url)
  assert.equal(find(tree, 'a').props.download, 'document.html')
  assert.equal(h.created[1].blob, htmlBlob)
  assert.deepEqual(h.revoked, [h.created[0].url])
})

test('inline PDF fills a section without a portal, dialog, close button, or focus change and cleans up on unmount', async t => {
  const h = harness(t)
  h.props.inline = true
  delete h.props.onClose
  let tree = h.render()
  assert.equal(tree.type, 'section')
  assert.equal(find(tree, 'dialog'), undefined)
  assert.equal(button(tree, '닫기'), undefined)
  assert.equal(nodes(tree).some(node => node.props?.autoFocus), false)
  assert.equal(h.portalCalls, 0); assert.equal(h.element.opens, 0)
  h.calls[0].resolve(pdf())
  tree = await h.settle()
  assert.equal(h.created[0].blob.type, 'application/pdf')
  assert.equal(find(tree, 'iframe').props.src, `${h.created[0].url}#toolbar=0&navpanes=0&view=FitH`)
  assert.equal(find(tree, 'a').props.href, h.created[0].url)
  assert.equal(find(tree, 'a').props.download, h.props.filename)
  h.unmount()
  assert.equal(h.calls[0].signal.aborted, true)
  assert.deepEqual(h.revoked, [h.created[0].url])
  assert.equal(h.element.closes, 0); assert.equal(h.trigger.focused, 0)
  assert.equal(h.portalCalls, 0); assert.equal(h.closeCalls, 0)
})

test('an unmounted inline viewer ignores late classification without leaking an object URL or changing focus', async t => {
  let finishPreview
  const h = harness(t, () => new Promise(resolve => { finishPreview = resolve }))
  h.props.inline = true
  delete h.props.onClose
  h.render(); h.calls[0].resolve(pdf())
  await h.settle()
  h.unmount()
  assert.equal(h.calls[0].signal.aborted, true)
  finishPreview({ kind: 'pdf', blob: pdf() })
  await tick()
  assert.deepEqual(h.created, []); assert.deepEqual(h.revoked, [])
  assert.equal(h.lateUpdates, 0); assert.equal(h.trigger.focused, 0)
})

test('inline read errors can retry and recovered text remains inert while unsupported HTML is download-only', async t => {
  const h = harness(t)
  h.props.inline = true
  delete h.props.onClose
  h.props.filename = '메모.txt'
  h.render(); h.calls[0].reject(new Error('읽기 실패'))
  let tree = await h.settle()
  assert.ok(nodes(tree).some(node => node.props?.role === 'alert'))
  button(tree, '다시 불러오기').props.onClick(); h.render()
  assert.equal(h.calls[0].signal.aborted, true)
  const markup = '<script>alert("text only")</script>'
  h.calls[1].resolve(new Blob([markup], { type: 'text/plain' }))
  tree = await h.settle()
  assert.equal(find(tree, 'pre').props.children, markup)
  assert.equal(find(tree, 'pre').props.dangerouslySetInnerHTML, undefined)
  assert.equal(find(tree, 'iframe'), undefined)
  h.props.id = 'html'; h.props.filename = 'document.html'; h.render()
  h.calls[2].resolve(new Blob([markup], { type: 'text/html' }))
  tree = await h.settle()
  assert.equal(find(tree, 'iframe'), undefined); assert.equal(find(tree, 'img'), undefined)
  assert.equal(find(tree, 'pre'), undefined)
  assert.equal(find(tree, 'a').props.download, 'document.html')
  assert.deepEqual(h.revoked, [h.created[0].url])
  assert.equal(h.portalCalls, 0)
})
