export type AttachmentPreview =
  | { kind: 'pdf' | 'image'; blob: Blob }
  | { kind: 'text'; text: string; truncated: boolean }
  | { kind: 'unsupported' }

const TEXT_PREVIEW_BYTES = 256 * 1024

function matches(bytes: Uint8Array, signature: number[], offset = 0): boolean {
  return signature.every((value, index) => bytes[offset + index] === value)
}

function imageMime(bytes: Uint8Array): string | undefined {
  if (matches(bytes, [0x89, 0x50, 0x4e, 0x47, 0x0d, 0x0a, 0x1a, 0x0a])) return 'image/png'
  if (matches(bytes, [0xff, 0xd8, 0xff])) return 'image/jpeg'
  if (matches(bytes, [0x47, 0x49, 0x46, 0x38, 0x37, 0x61])
    || matches(bytes, [0x47, 0x49, 0x46, 0x38, 0x39, 0x61])) return 'image/gif'
  if (matches(bytes, [0x52, 0x49, 0x46, 0x46])
    && matches(bytes, [0x57, 0x45, 0x42, 0x50], 8)) return 'image/webp'
  if (matches(bytes, [0x42, 0x4d])) return 'image/bmp'
}

function decodeText(bytes: Uint8Array, truncated: boolean): string {
  // A byte limit may split the last character; streaming decoding omits that fragment.
  const options = { stream: truncated }
  try {
    return new TextDecoder('utf-8', { fatal: true }).decode(bytes, options)
  } catch {
    try {
      return new TextDecoder('euc-kr').decode(bytes, options)
    } catch {
      return new TextDecoder('utf-8').decode(bytes, options)
    }
  }
}

export async function attachmentPreview(blob: Blob, filename: string): Promise<AttachmentPreview> {
  const header = new Uint8Array(await blob.slice(0, 16).arrayBuffer())
  if (matches(header, [0x25, 0x50, 0x44, 0x46, 0x2d])) {
    return { kind: 'pdf', blob: blob.slice(0, blob.size, 'application/pdf') }
  }
  const mime = imageMime(header)
  if (mime) return { kind: 'image', blob: blob.slice(0, blob.size, mime) }

  const declaredMime = blob.type.split(';', 1)[0].trim().toLowerCase()
  if (declaredMime !== 'text/plain' && declaredMime !== 'text/csv'
    && !/\.(txt|csv|log)$/i.test(filename.trim())) return { kind: 'unsupported' }

  const truncated = blob.size > TEXT_PREVIEW_BYTES
  const bytes = new Uint8Array(await blob.slice(0, TEXT_PREVIEW_BYTES).arrayBuffer())
  return { kind: 'text', text: decodeText(bytes, truncated), truncated }
}
