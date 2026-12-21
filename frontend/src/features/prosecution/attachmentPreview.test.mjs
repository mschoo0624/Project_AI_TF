import assert from 'node:assert/strict'
import test from 'node:test'

import { loadTypescript } from '../../../tests/support/load-typescript.mjs'

const { attachmentPreview } = loadTypescript(new URL('./attachmentPreview.ts', import.meta.url))
const textLimit = 256 * 1024

test('stored octet-stream PDF is normalized without changing its original bytes', async () => {
  const bytes = new Uint8Array([0x25, 0x50, 0x44, 0x46, 0x2d, 0x31, 0x2e, 0x37, 0x0a, 0x00, 0xff])
  const source = new Blob([bytes], { type: 'application/octet-stream' })
  const result = await attachmentPreview(source, 'saved-card.bin')
  assert.equal(result.kind, 'pdf')
  assert.equal(result.blob.type, 'application/pdf')
  assert.deepEqual(new Uint8Array(await result.blob.arrayBuffer()), bytes)
  assert.equal(source.type, 'application/octet-stream')
})

for (const [mime, signature] of [
  ['image/png', [0x89, 0x50, 0x4e, 0x47, 0x0d, 0x0a, 0x1a, 0x0a]],
  ['image/jpeg', [0xff, 0xd8, 0xff]],
  ['image/gif', [0x47, 0x49, 0x46, 0x38, 0x37, 0x61]],
  ['image/gif', [0x47, 0x49, 0x46, 0x38, 0x39, 0x61]],
  ['image/webp', [0x52, 0x49, 0x46, 0x46, 0x00, 0x00, 0x00, 0x00, 0x57, 0x45, 0x42, 0x50]],
  ['image/bmp', [0x42, 0x4d]],
]) {
  test(`raster signature ${signature.join('-')} determines ${mime} and preserves bytes`, async () => {
    const bytes = new Uint8Array([...signature, 0x00, 0xff, 0x22])
    const result = await attachmentPreview(new Blob([bytes], { type: 'application/octet-stream' }), 'attachment.bin')
    assert.equal(result.kind, 'image')
    assert.equal(result.blob.type, mime)
    assert.deepEqual(new Uint8Array(await result.blob.arrayBuffer()), bytes)
  })
}

test('HTML and SVG cannot become active previews through PDF or raster metadata', async () => {
  for (const [content, type, filename] of [
    ['<!doctype html><script>alert(1)</script>', 'application/pdf', 'document.pdf'],
    ['<html><body>document</body></html>', 'text/html', 'document.pdf'],
    ['<svg xmlns="http://www.w3.org/2000/svg" onload="alert(1)"/>', 'image/png', 'photo.png'],
    ['<svg/>', 'image/svg+xml', 'photo.svg'],
    ['prefix %PDF-1.7', 'application/pdf', 'document.pdf'],
  ]) {
    assert.deepEqual(await attachmentPreview(new Blob([content], { type }), filename), { kind: 'unsupported' })
  }
})

test('unsupported formats and incomplete or mismatched signatures stay unsupported', async () => {
  for (const [bytes, type, filename] of [
    [[0x50, 0x4b, 0x03, 0x04], 'application/vnd.openxmlformats-officedocument.wordprocessingml.document', 'file.docx'],
    [[0x89, 0x50, 0x4e, 0x47], 'image/png', 'file.png'],
    [[0x52, 0x49, 0x46, 0x46, 0, 0, 0, 0, 0x57, 0x41, 0x56, 0x45], 'image/webp', 'file.webp'],
    [[], 'application/pdf', 'empty.pdf'],
    [[0x7b, 0x7d], 'application/json', 'file.json'],
  ]) {
    assert.deepEqual(await attachmentPreview(new Blob([new Uint8Array(bytes)], { type }), filename), { kind: 'unsupported' })
  }
})

test('only allowed text MIME types or extensions produce inert text', async () => {
  const text = '<script>not executed</script>\n자료,값'
  for (const [type, filename] of [
    ['text/plain; charset=utf-8', 'no-extension'], ['text/csv', 'report'],
    ['application/octet-stream', 'record.TXT'], ['', 'report.csv'], ['', 'events.LOG'],
  ]) {
    assert.deepEqual(await attachmentPreview(new Blob([text], { type }), filename), {
      kind: 'text', text, truncated: false,
    })
  }
  assert.deepEqual(await attachmentPreview(new Blob([text], { type: 'text/html' }), 'file.html'), { kind: 'unsupported' })
})

test('UTF-8 BOM and legacy Korean text decode without adding a BOM', async () => {
  const utf8 = new Blob([new Uint8Array([0xef, 0xbb, 0xbf]), '한글'], { type: 'text/plain' })
  const eucKr = new Blob([new Uint8Array([0xc7, 0xd1, 0xb1, 0xdb])], { type: 'text/plain' })
  for (const blob of [utf8, eucKr]) {
    assert.deepEqual(await attachmentPreview(blob, 'memo.txt'), { kind: 'text', text: '한글', truncated: false })
  }
})

test('text preview reads at most 256 KiB and reports truncation at the byte boundary', async () => {
  const slices = []
  class BoundedBlob extends Blob {
    arrayBuffer() { throw new Error('Do not read the whole attachment') }
    slice(start, end, type) {
      slices.push([start, end])
      return super.slice(start, end, type)
    }
  }
  const prefix = 'a'.repeat(textLimit - 1)
  const blob = new BoundedBlob([prefix, '한글'], { type: 'text/plain' })
  assert.deepEqual(await attachmentPreview(blob, 'large.txt'), { kind: 'text', text: prefix, truncated: true })
  assert.deepEqual(slices, [[0, 16], [0, textLimit]])
  const exact = await attachmentPreview(new Blob(['a'.repeat(textLimit)], { type: 'text/plain' }), 'exact.txt')
  assert.equal(exact.truncated, false)
  assert.equal(exact.text.length, textLimit)
})
