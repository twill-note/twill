// Run against an isolated backend/Vite workspace named twill-qa-notes.
// No AI turns are sent. Real Chromium input and the system image clipboard are used.
const { app, BrowserWindow, clipboard, ipcMain, nativeImage } = require('electron')
const assert = require('node:assert/strict')
const fs = require('node:fs')
const os = require('node:os')
const path = require('node:path')
const profile = fs.mkdtempSync(path.join(os.tmpdir(), 'twill-chat-image-'))
app.setPath('userData', profile)
app.on('window-all-closed', () => {})
app.whenReady().then(async () => {
  let win, failed = false
  const savedClipboard = clipboard.availableFormats().map(format => [format, clipboard.readBuffer(format)])
  const origin = process.env.TWILL_QA_URL || 'http://127.0.0.1:18872'
  const { registerImageClipboard } = await import('../electron/image-clipboard.mjs')
  registerImageClipboard(origin)
  ipcMain.on('desktop:local-storage-load', event => { event.returnValue = {} })
  ipcMain.on('desktop:local-storage-save', event => { event.returnValue = true })
  ipcMain.handle('desktop:window-command', () => false)
  ipcMain.handle('desktop:is-byeori-window-open', () => false)
  const create = () => new BrowserWindow({ show: false, width: 1500, height: 1000,
    webPreferences: { preload: path.resolve(__dirname, '../electron/preload.cjs'), contextIsolation: true, backgroundThrottling: false } })
  const run = async code => {
    const result = await win.webContents.executeJavaScript(`Promise.resolve().then(() => ${code}).then(value => ({ value }), error => ({ error: error.stack || String(error) }))`)
    if (result.error) throw Error(result.error)
    return result.value
  }
  const pause = ms => new Promise(resolve => setTimeout(resolve, ms))
  const wait = async (fn, label) => { for (let i = 0; i < 150; i++) { if (await fn()) return; await pause(100) } throw Error(label) }
  const setup = String.raw`(async () => {
    const url = p => performance.getEntriesByType('resource').find(e => new URL(e.name).pathname === p)?.name ?? p
    const { useAppStore: store } = await import(url('/src/store.ts'))
    const { useAiStore: ai } = await import(url('/src/aiStore.ts'))
    const { api } = await import(url('/src/api.ts'))
    const { prepareForRestart } = await import(url('/src/restartGuards.ts'))
    for (let i = 0; !store.getState().workspaceReady && i < 150; i++) await new Promise(r => setTimeout(r, 100))
    if (!store.getState().root.replaceAll('\\', '/').endsWith('/twill-qa-notes')) throw Error('isolated workspace required')
    window.qa = { store, ai, api, url, prepareForRestart }
  })()`
  try {
    win = create(); await win.loadURL(origin); await run(setup)
    const fixture = await run(String.raw`(async () => {
      const { store, api } = qa
      const canvas = document.createElement('canvas'); canvas.width = 640; canvas.height = 480
      const ctx = canvas.getContext('2d'); ctx.fillStyle = '#476ce0'; ctx.fillRect(0, 0, 640, 480)
      const png = await new Promise(resolve => canvas.toBlob(resolve, 'image/png'))
      qa.png = png
      const asset = await api.uploadAsset(new File([png], 'original.png', { type: 'image/png' }))
      const note = 'image-regression-' + Date.now() + '.md'
      await api.createEntry(note, 'file')
      const content = await api.getContent(note)
      await api.saveContent(note, content.frontmatter, '![legacy](http://127.0.0.1:1' + asset + ')\n\n붙여넣기 위치', content.mtime)
      await store.getState().refreshTree(); store.getState().openFile(note)
      qa.note = note
      return { note, png: canvas.toDataURL('image/png'), root: store.getState().root }
    })()`)
    await wait(() => run(`document.querySelector('.bn-editor img')?.naturalWidth === 640`), 'legacy port image did not load')
    // Binary clipboard content must take precedence over an unusable HTML image URL.
    clipboard.write({ image: nativeImage.createFromDataURL(fixture.png), html: '<img src="blob:http://127.0.0.1:1/expired">' })
    await run(`(() => {
      const editor = document.querySelector('.bn-editor'); editor.focus()
      const paragraph = [...editor.querySelectorAll('[data-content-type="paragraph"]')].at(-1)
      const range = document.createRange(); range.selectNodeContents(paragraph); range.collapse(false)
      const selection = getSelection(); selection.removeAllRanges(); selection.addRange(range)
    })()`)
    win.webContents.paste()
    await wait(() => run(`document.querySelectorAll('.bn-editor img').length === 2 && [...document.querySelectorAll('.bn-editor img')].every(img => img.naturalWidth === 640)`), 'native clipboard image upload missing')
    await run('qa.prepareForRestart()')
    const saved = await run('qa.api.getContent(qa.note)')
    assert(!/blob:|data:image|http:\/\/127\.0\.0\.1/.test(saved.body), saved.body.slice(0, 300))
    const assets = [...saved.body.matchAll(/!\[[^\]]*\]\((\/assets\/[^)]+)\)/g)].map(match => match[1])
    assert.equal(assets.length, 2)
    for (const asset of assets) assert(fs.statSync(path.join(fixture.root, decodeURIComponent(asset))).size > 100)
    // Real click -> shared lightbox -> zoom -> copy -> Escape.
    const point = await run(`(() => { const img = document.querySelector('.bn-editor img'); img.scrollIntoView({block:'center'}); const r=img.getBoundingClientRect(); return {x:Math.round(r.x+r.width/2),y:Math.round(r.y+r.height/2)} })()`)
    win.webContents.sendInputEvent({ type: 'mouseDown', button: 'left', clickCount: 1, ...point })
    win.webContents.sendInputEvent({ type: 'mouseUp', button: 'left', clickCount: 1, ...point })
    await wait(() => run(`!!document.querySelector('[aria-label="이미지 확대"]')`), 'document image popup missing')
    const before = await run(`parseInt(document.querySelector('[aria-label="이미지 배율"]').textContent)`)
    await run(`document.querySelector('[aria-label="이미지 확대"]').click()`)
    assert((await run(`parseInt(document.querySelector('[aria-label="이미지 배율"]').textContent)`)) > before)
    await run(`new Promise(resolve => requestAnimationFrame(() => requestAnimationFrame(resolve)))`)
    assert.equal(await run(`getComputedStyle(document.querySelector('[aria-label="이미지 확대"]')).color`), 'rgb(245, 245, 245)')
    fs.writeFileSync(path.join(profile, 'preview.png'), (await win.webContents.capturePage()).toPNG())
    clipboard.clear(); win.webContents.copy()
    await wait(() => !clipboard.readImage().isEmpty(), 'lightbox copy missing')
    assert.deepEqual(clipboard.readImage().getSize(), { width: 640, height: 480 })
    win.webContents.sendInputEvent({ type: 'keyDown', keyCode: 'Escape' })
    await wait(() => run(`!document.querySelector('[aria-label="이미지 확대"]')`), 'Escape did not close popup')
    fs.writeFileSync(path.join(profile, 'document.png'), (await win.webContents.capturePage()).toPNG())
    // Recreate Chromium completely; only the files on disk can supply the images.
    win.destroy(); win = create(); await win.loadURL(origin); await run(setup)
    await run(`qa.store.getState().openFile(${JSON.stringify(fixture.note)})`)
    await wait(() => run(`document.querySelectorAll('.bn-editor img').length === 2 && [...document.querySelectorAll('.bn-editor img')].every(img => img.naturalWidth === 640)`), 'reopened clipboard image missing')
    console.log('document paste, persistence, popup, zoom and copy passed')

    await run(String.raw`(async () => {
      const { store, ai, api, url } = qa
      api.ai.status = async () => ({ engine: 'codex', available: true, logged_in: true })
      api.ai.models = async () => ({ models: [] }); api.ai.usageLimits = async () => ({ available: false, blocked: false })
      await ai.getState().loadSessions()
      ai.setState({ loadSessions: async () => {} })
      const { notifyAiEngineChanged } = await import(url('/src/aiMaintenance.ts')); notifyAiEngineChanged()
      const id = await ai.getState().newChatSession({ title: '이미지와 텍스트 QA' })
      qa.chatId = id
      ai.setState(state => ({sessions: state.sessions.map(s => s.id === id ? {...s, messages: [
        {role:'user',content:'앞 설명 ' + String.fromCharCode(96).repeat(3) + ' // 코드입니다 int a = b; ' + String.fromCharCode(96).repeat(3) + ' 뒤 설명'},
        {role:'assistant',content: Array.from({length: 20}, (_, i) => '드래그 선택 테스트 문장 ' + i).join('\n\n')},
      ]} : s)}))
      store.getState().openAiSession(id)
    })()`)
    await wait(() => run(`!!document.querySelector('[data-ai-conversation="'+qa.chatId+'"] textarea')`), 'chat missing')
    await run(`(() => { qa.chat = document.querySelector('[data-ai-conversation="'+qa.chatId+'"]'); if (!qa.chat.querySelector('.chat-user-bubble pre code')?.textContent.includes('// 코드입니다 int a = b;')) throw Error('incorrect fence rendering') })()`)
    // File drag events attach both images and files, with partial failures visible.
    await run(String.raw`(async () => {
      const { api, chat } = qa
      const upload = api.uploadAsset
      qa.releaseUpload = null
      api.uploadAsset = async file => {
        if (file.name === 'drop.txt') await new Promise(resolve => { qa.releaseUpload = resolve })
        return upload(file)
      }
      const transfer = new DataTransfer()
      transfer.items.add(new File(['dragged file'], 'drop.txt', {type:'text/plain'}))
      transfer.items.add(new File([await (await fetch(chat.ownerDocument.querySelector('.bn-editor img')?.src || '/assets/no-image')).blob()], 'drop.png', {type:'image/png'}))
      chat.dispatchEvent(new DragEvent('dragenter', {bubbles:true,cancelable:true,dataTransfer:transfer}))
      chat.dispatchEvent(new DragEvent('dragover', {bubbles:true,cancelable:true,dataTransfer:transfer}))
      chat.dispatchEvent(new DragEvent('drop', {bubbles:true,cancelable:true,dataTransfer:transfer}))
      qa.restoreUpload = () => { api.uploadAsset = upload }
    })()`)
    await wait(() => run(`!!qa.releaseUpload && qa.chat.querySelector('[aria-label="전송"]')?.disabled`), 'send not blocked while upload pending')
    await run('qa.releaseUpload()')
    await wait(() => run(`qa.chat.textContent.includes('drop.txt') && qa.chat.textContent.includes('drop.png') && !qa.chat.querySelector('[aria-label="파일 업로드 중"]')`), 'drag attachments missing')
    await run('qa.restoreUpload()')
    // Pointer resizing grows upwards and shrinks without eating message text selection.
    const resize = await run(`(() => {const e=qa.chat.querySelector('[aria-label="입력창 높이 조절"]');const r=e.getBoundingClientRect();return {x:Math.round(r.x+r.width/2),y:Math.round(r.y+r.height/2),height:qa.chat.querySelector('textarea').clientHeight}})()`)
    win.webContents.sendInputEvent({type:'mouseDown',button:'left',x:resize.x,y:resize.y})
    win.webContents.sendInputEvent({type:'mouseMove',button:'left',x:resize.x,y:resize.y-100})
    win.webContents.sendInputEvent({type:'mouseUp',button:'left',x:resize.x,y:resize.y-100})
    await wait(() => run(`qa.chat.querySelector('textarea').clientHeight > ${resize.height + 50}`), 'input drag resize failed')
    const textPoint = await run(`(() => {const p=qa.chat.querySelector('.chat-assistant-bubble p');p.scrollIntoView({block:'center'}); const r=p.getBoundingClientRect();return {x:Math.round(r.x+2),y:Math.round(r.y+r.height/2),end:Math.round(r.right-2)}})()`)
    win.webContents.sendInputEvent({type:'mouseDown',button:'left',x:textPoint.x,y:textPoint.y})
    for (let x=textPoint.x+10; x<textPoint.end; x+=10) win.webContents.sendInputEvent({type:'mouseMove',button:'left',x,y:textPoint.y})
    win.webContents.sendInputEvent({type:'mouseUp',button:'left',x:textPoint.end,y:textPoint.y})
    await wait(() => run(`getSelection().toString().includes('드래그 선택')`), 'native text selection failed')
    const selected = await run('getSelection().toString()')
    clipboard.clear(); win.webContents.copy(); await wait(() => clipboard.readText() === selected, 'selected reply copy failed')
    const scrollBefore = await run('qa.chat.querySelector("[data-ai-message-scroll]").scrollTop')
    await run(`qa.ai.setState(state=>({sessions:state.sessions.map(s=>s.id===qa.chatId?{...s,messages:s.messages.map(m=>m.role==='assistant'?{...m,content:m.content.replace('테스트 문장 0','테스트 문장 0 이어지는 답변'),streaming:true}:m)}:s)}))`)
    await pause(200)
    assert.equal(await run('getSelection().toString()'), selected)
    assert.equal(await run('qa.chat.querySelector("[data-ai-message-scroll]").scrollTop'), scrollBefore)

    await run(String.raw`qa.ai.setState(state=>({sessions:state.sessions.map(s=>s.id===qa.chatId?{...s,messages:[...s.messages,{role:'assistant',content:'추가 스트리밍 출력\n'.repeat(100),streaming:true}]}:s)}))`)
    await pause(200)
    assert.equal(await run('getSelection().toString()'), selected)
    assert.equal(await run('qa.chat.querySelector("[data-ai-message-scroll]").scrollTop'), scrollBefore)
    fs.writeFileSync(path.join(profile, 'chat.png'), (await win.webContents.capturePage()).toPNG())
    await run('getSelection().removeAllRanges()')
    await wait(() => run(`qa.chat.textContent.includes('이어지는 답변')`), 'stream did not resume after selection was cleared')

    console.log(JSON.stringify({nativePaste:true, diskAssets:true, reopen:true, zoom:true, imageCopy:true, fileDrop:true, resize:true, nativeSelection:true, textCopy:true, selectionDuringStreaming:true, screenshots:profile}))
  } catch (error) {
    failed = true; console.error(error)
    if (win && !win.isDestroyed()) {
      fs.writeFileSync(path.join(profile, 'failed.png'), (await win.webContents.capturePage()).toPNG())
      console.error('Screenshot:', path.join(profile, 'failed.png'))
      console.error(await run(`JSON.stringify({dialogs:[...document.querySelectorAll('[role="dialog"]')].map(e=>e.textContent),body:document.body.innerText.slice(-1500)})`).catch(String))
    }
  } finally {
    clipboard.clear(); for (const [format,data] of savedClipboard) clipboard.writeBuffer(format,data)
    app.exit(failed ? 1 : 0)
  }
})
