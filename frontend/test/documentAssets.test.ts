import { test } from 'node:test'
import assert from 'node:assert/strict'
import { createDocumentAssets, normalizeDocumentAssets, stableAssetUrl } from '../src/documentAssets.ts'

function editorFixture(url = '') {
  const blocks = [{ id: 'image', type: 'image', props: { url, name: 'clipboard.png' } }]
  return {
    document: blocks,
    getBlock: (id: string) => blocks.find(block => block.id === id),
    updateBlock: (id: string, update: { props: { url: string } }) => { blocks.find(block => block.id === id)!.props.url = update.props.url },
  }
}

test('old desktop ports become relative asset URLs, including nested image snapshots', () => {
  const blocks = [{ type: 'column', children: [{ type: 'image', props: { url: 'http://127.0.0.1:9999/assets/copied.png', previewWidth: 200 } }] }]
  assert.equal(normalizeDocumentAssets(blocks)[0].children[0].props.url, '/assets/copied.png')
  assert.equal(blocks[0].children[0].props.url, 'http://127.0.0.1:9999/assets/copied.png')
  assert.equal(stableAssetUrl('https://example.com/assets/image.png'), 'https://example.com/assets/image.png')
})

test('saving immediately after a paste waits for bytes to be uploaded and persists the resulting URL', async () => {
  let resolveUpload!: (url: string) => void
  const assets = createDocumentAssets(() => new Promise(resolve => { resolveUpload = resolve }), () => {})
  const editor = editorFixture()
  void assets.uploadFile(new File(['image'], 'clipboard.png'), 'image')
  let saved = false
  const save = assets.prepareForSave(editor as never).then(() => { saved = true })
  await Promise.resolve()
  assert.equal(saved, false)
  resolveUpload('/assets/stored.png')
  await save
  assert.equal(editor.document[0].props.url, '/assets/stored.png')
})

test('a failed upload blocks a successful save until the failed image is removed', async () => {
  const errors: unknown[] = []
  const assets = createDocumentAssets(async () => { throw new Error('disk full') }, error => errors.push(error))
  const editor = editorFixture()
  await assert.rejects(assets.uploadFile(new File(['image'], 'clipboard.png'), 'image'), /disk full/)
  await assert.rejects(assets.prepareForSave(editor as never), /disk full/)
  assert.equal(errors.length, 1)
  editor.document.splice(0)
  await assets.prepareForSave(editor as never)
})

test('temporary image URLs are uploaded once and replaced before Markdown and snapshot serialization', async () => {
  const files: File[] = []
  const assets = createDocumentAssets(async file => { files.push(file); return '/assets/persistent.png' }, () => {})
  const editor = editorFixture('data:image/png;base64,aW1hZ2U=')
  await assets.prepareForSave(editor as never)
  await assets.prepareForSave(editor as never)
  assert.equal(files.length, 1)
  assert.equal(files[0].type, 'image/png')
  assert.equal(await files[0].text(), 'image')
  assert.equal(editor.document[0].props.url, '/assets/persistent.png')
})

test('a revoked blob URL fails explicitly without replacing or silently losing the image', async () => {
  const assets = createDocumentAssets(async () => { throw Error('unexpected upload') }, () => {})
  const editor = editorFixture('blob:http://127.0.0.1:1/expired')
  await assert.rejects(assets.prepareForSave(editor as never))
  assert.equal(editor.document[0].props.url, 'blob:http://127.0.0.1:1/expired')
})
