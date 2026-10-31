// Exercise the real main-process close/menu lifecycle. Only the native dialog
// response is controlled; document-save guards and IPC are production code.
const { app, BrowserWindow, dialog } = require('electron')
const assert = require('node:assert/strict')
const fs = require('node:fs')
const os = require('node:os')
const path = require('node:path')
const profile = fs.mkdtempSync(path.join(os.tmpdir(), 'twill-quit-confirm-'))
app.setPath('appData', profile)
app.setPath('userData', path.join(profile, 'renderer'))
process.argv.push('--url=' + (process.env.TWILL_QA_URL || 'http://127.0.0.1:18872'), '--no-backend')
const requests = [], errors = []
dialog.showMessageBox = async (parent, options) => new Promise(resolve => requests.push({ parent, options, resolve }))
dialog.showErrorBox = (title, detail) => errors.push({ title, detail })
const pause = ms => new Promise(resolve => setTimeout(resolve, ms))
const wait = async (fn, label) => { for (let i=0;i<150;i++) { if (await fn()) return; await pause(100) } throw Error(label) }
let finalQuit = false
const timeout = setTimeout(() => { console.error('Quit test timed out', {requests:requests.length, errors}); app.exit(1) }, 45000)
app.on('will-quit', () => {
  assert(finalQuit, 'app exited before confirmation and document save')
  clearTimeout(timeout)
  console.log(JSON.stringify({windowCloseConfirmation:true, menuQuitConfirmation:true, cancelPreservesWindow:true, duplicatePromptPrevented:true, failedSavePreventsQuit:true, waitsForSave:true, confirmedQuit:true}))
})
;(async () => {
  await import('../electron/main.mjs')
  await app.whenReady()
  let win
  await wait(async () => {
    win = BrowserWindow.getAllWindows()[0]
    return win && !win.webContents.isLoadingMainFrame() && await win.webContents.executeJavaScript('!!document.querySelector("#workspace-sidebar")').catch(() => false)
  }, 'main window not ready')
  const run = code => win.webContents.executeJavaScript(code)
  await run(String.raw`(async () => {
    const url=p=>performance.getEntriesByType('resource').find(e=>new URL(e.name).pathname===p)?.name??p
    const {registerRestartGuard}=await import(url('/src/restartGuards.ts'))
    window.qaSaves=0;window.qaFail=true
    registerRestartGuard(async()=>{
      window.qaSaves++
      if(window.qaFail) throw Error('QA save failed')
      await new Promise(resolve=>{window.qaReleaseSave=resolve})
    })
  })()`)
  win.close()
  await wait(() => requests.length === 1, 'close confirmation missing')
  assert.equal(requests[0].parent, win)
  assert.equal(requests[0].options.cancelId, 0)
  assert.equal(requests[0].options.defaultId, 0)
  assert.deepEqual(requests[0].options.buttons, ['취소','종료'])
  win.close(); app.quit(); await pause(150)
  assert.equal(requests.length, 1)
  requests[0].resolve({response:0}); await pause(150)
  assert(!win.isDestroyed()); assert.equal(await run('qaSaves'), 0)
  app.quit()
  await wait(() => requests.length === 2, 'menu quit confirmation missing')
  requests[1].resolve({response:1})
  await wait(() => errors.length === 1, 'failed document save did not block quit')
  assert.match(errors[0].detail, /QA save failed/)
  assert(!win.isDestroyed())
  await run('window.qaFail=false')
  win.close()
  await wait(() => requests.length === 3, 'retry confirmation missing')
  requests[2].resolve({response:1})
  await wait(() => run('typeof window.qaReleaseSave === "function"'), 'save guard not awaited')
  win.close(); app.quit(); await pause(150)
  assert(!win.isDestroyed()); assert.equal(requests.length, 3)
  finalQuit = true
  await run('qaReleaseSave()')
})().catch(error => { console.error(error); clearTimeout(timeout); app.exit(1) })
