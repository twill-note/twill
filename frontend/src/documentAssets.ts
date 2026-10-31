import type { BlockNoteEditor, BlockNoteEditorOptions } from '@blocknote/core'

// The document schema also includes Twill's custom blocks.
// eslint-disable-next-line @typescript-eslint/no-explicit-any
type Editor = BlockNoteEditor<any, any, any>
// eslint-disable-next-line @typescript-eslint/no-explicit-any
type PasteHandler = NonNullable<BlockNoteEditorOptions<any, any, any>['pasteHandler']>
type AssetBlock = { id?: string; type?: string; props?: { url?: string; name?: string }; children?: AssetBlock[] }

/** BlockNote's HTML parser expands /assets URLs to the current server origin.
 * Older documents may therefore contain a port that changes on the next launch.
 */
export function stableAssetUrl(url: string): string {
  try {
    const parsed = new URL(url)
    if (/^https?:$/.test(parsed.protocol) && ['localhost', '127.0.0.1', '[::1]'].includes(parsed.hostname)
      && /^\/assets\/[^/]+$/.test(parsed.pathname)) return parsed.pathname
  } catch { /* Relative and temporary URLs are handled separately. */ }
  return url
}

export function normalizeDocumentAssets<T>(blocks: T[]): T[] {
  return blocks.map(value => {
    const block = value as AssetBlock
    return {
      ...block,
      ...(block.props?.url ? { props: { ...block.props, url: stableAssetUrl(block.props.url) } } : {}),
      ...(block.children ? { children: normalizeDocumentAssets(block.children) } : {}),
    } as T
  })
}

/** One manager per editor: saves wait for uploads, including a paste followed
 * immediately by app exit. A failed upload must never become a saved empty image.
 */
export function createDocumentAssets(upload: (file: File) => Promise<string>, onError: (error: unknown) => void) {
  const uploads = new Map<string, { promise: Promise<string>; url?: string; error?: unknown }>()
  const temporary = new Map<string, Promise<string>>()

  const uploadFile = (file: File, blockId?: string): Promise<string> => {
    const entry: { promise: Promise<string>; url?: string; error?: unknown } = { promise: Promise.resolve('') }
    entry.promise = upload(file).then(url => {
      entry.url = url
      return url
    }, error => {
      entry.error = error
      onError(error)
      throw error
    })
    if (blockId) uploads.set(blockId, entry)
    return entry.promise
  }

  const pasteHandler: PasteHandler = ({ event, editor, defaultPasteHandler }) => {
    const data = event.clipboardData
    const files = Array.from(data?.files ?? [])
    const html = data?.getData('text/html') ?? ''
    const richText = html && new DOMParser().parseFromString(html, 'text/html').body.textContent?.trim()
    // Rich document selections and code keep their normal paste behavior. A
    // clipboard image also carrying HTML must use its actual bytes, not its src.
    if (!files.length || data?.types.includes('blocknote/html') || richText
      || editor.prosemirrorState.selection.$from.parent.type.spec.code) return defaultPasteHandler()

    const blocks = files.map(file => ({
      type: file.type.startsWith('image/') ? 'image' : 'file',
      props: { name: file.name, url: '' },
    }))
    const current = editor.getTextCursorPosition().block
    const inserted = Array.isArray(current.content) && current.content.length === 0
      ? [editor.updateBlock(current, blocks[0]), ...editor.insertBlocks(blocks.slice(1), current, 'after')]
      : editor.insertBlocks(blocks, current, 'after')
    inserted.forEach((block, index) => {
      void uploadFile(files[index], block.id).then(url => {
        const current = editor.getBlock(block.id)
        if (current && !current.props.url) editor.updateBlock(block.id, { props: { url } })
      }).catch(() => { /* uploadFile reports the error and prepareForSave retains it. */ })
    })
    return true
  }

  const prepareForSave = async (editor: Editor) => {
    // Apply the completed URL here too: BlockNote updates its placeholder after
    // uploadFile resolves, which can race a simultaneous save/restart guard.
    for (const [id, entry] of uploads) {
      try { await entry.promise } catch { /* Check whether the failed block still exists. */ }
      const block = editor.getBlock(id)
      if (!block || ('url' in block.props && block.props.url)) {
        uploads.delete(id)
        continue
      }
      if (entry.error) throw entry.error
      if (entry.url) editor.updateBlock(id, { props: { url: entry.url } })
      uploads.delete(id)
    }

    const persist = async (blocks: AssetBlock[]) => {
      for (const block of blocks) {
        const source = block.props?.url
        if (block.id && source) {
          let url = stableAssetUrl(source)
          if (block.type === 'image' && /^(?:blob:|data:image\/)/i.test(source)) {
            let pending = temporary.get(source)
            if (!pending) {
              pending = (async () => {
                const response = await fetch(source)
                if (!response.ok) throw new Error('붙여넣은 이미지를 읽을 수 없습니다. 이미지를 다시 붙여넣어 주세요.')
                const blob = await response.blob()
                if (!blob.type.startsWith('image/')) throw new Error('이미지 형식을 읽을 수 없습니다.')
                const extension = blob.type.split('/')[1].replace('svg+xml', 'svg').replace('jpeg', 'jpg')
                return upload(new File([blob], block.props?.name || `pasted-image.${extension}`, { type: blob.type }))
              })()
              temporary.set(source, pending)
              void pending.catch(() => temporary.delete(source))
            }
            url = await pending
          }
          const latest = editor.getBlock(block.id)
          if (url !== source && latest && latest.props.url === source) editor.updateBlock(block.id, { props: { url } })
        }
        if (block.children) await persist(block.children)
      }
    }
    await persist(editor.document)
    return editor.document
  }

  return { uploadFile, pasteHandler, prepareForSave }
}
