import { useCallback, useEffect, useRef, useState } from 'react'
import { createPortal } from 'react-dom'
import { copyImageToClipboard } from '../imageClipboard'
import { tr } from '../i18n'

export type PreviewImage = { url: string; name?: string; alt?: string }

/** Shared by documents, task descriptions and AI conversations. */
export default function ImageLightbox({ image, onClose }: { image: PreviewImage; onClose: () => void }) {
  const panelRef = useRef<HTMLDivElement>(null)
  const viewportRef = useRef<HTMLDivElement>(null)
  const closeRef = useRef<HTMLButtonElement>(null)
  const [natural, setNatural] = useState({ width: 0, height: 0 })
  const [viewport, setViewport] = useState({ width: 0, height: 0 })
  const [zoom, setZoom] = useState<number | null>(null)
  const [error, setError] = useState('')
  const [copied, setCopied] = useState(false)
  const drag = useRef<{ x: number; y: number; left: number; top: number } | null>(null)
  const fit = natural.width && viewport.width
    ? Math.min(1, (viewport.width - 32) / natural.width, (viewport.height - 32) / natural.height)
    : 1
  const scale = zoom ?? fit
  const changeZoom = useCallback((factor: number) => setZoom(value => Math.max(0.1, Math.min(8, (value ?? fit) * factor))), [fit])
  const label = image.alt || image.name || tr('이미지 미리보기')

  useEffect(() => {
    const previous = document.activeElement instanceof HTMLElement ? document.activeElement : null
    closeRef.current?.focus()
    const key = (event: KeyboardEvent) => {
      if (event.key === 'Escape') { event.preventDefault(); event.stopPropagation(); onClose() }
      if ((event.ctrlKey || event.metaKey) && event.key.toLowerCase() === 'c') {
        event.preventDefault()
        void copyImageToClipboard(image.url).catch(() => setError(tr('이미지 복사에 실패했습니다.')))
      }
      if (event.key === 'Tab') {
        const buttons = Array.from(panelRef.current?.querySelectorAll<HTMLButtonElement>('button:not(:disabled)') ?? [])
        const first = buttons[0], last = buttons.at(-1)
        if (event.shiftKey && document.activeElement === first) { event.preventDefault(); last?.focus() }
        else if (!event.shiftKey && document.activeElement === last) { event.preventDefault(); first?.focus() }
      }
    }
    window.addEventListener('keydown', key, true)
    return () => { window.removeEventListener('keydown', key, true); previous?.focus({ preventScroll: true }) }
  }, [image.url, onClose])

  useEffect(() => {
    const element = viewportRef.current
    if (!element) return
    const observer = new ResizeObserver(() => setViewport({ width: element.clientWidth, height: element.clientHeight }))
    observer.observe(element)
    return () => observer.disconnect()
  }, [])

  useEffect(() => {
    const element = viewportRef.current
    if (!element) return
    const wheel = (event: WheelEvent) => {
      if (!event.ctrlKey && !event.metaKey) return
      event.preventDefault()
      changeZoom(event.deltaY < 0 ? 1.15 : 1 / 1.15)
    }
    element.addEventListener('wheel', wheel, { passive: false })
    return () => element.removeEventListener('wheel', wheel)
  }, [changeZoom])

  const buttonClass = 'shrink-0 rounded px-2 py-1 text-[12px] hover:bg-white/20 focus-visible:outline focus-visible:outline-2 focus-visible:outline-white disabled:opacity-40'
  return createPortal(
    <div className="fixed inset-0 z-[210] flex items-center justify-center bg-black/75 p-4 backdrop-blur-[2px]"
      onMouseDown={event => { if (event.target === event.currentTarget) onClose() }}>
      <div ref={panelRef} role="dialog" aria-modal="true" aria-label={label}
        onCopy={event => {
          event.preventDefault()
          void copyImageToClipboard(image.url).then(() => setCopied(true), () => setError(tr('이미지 복사에 실패했습니다.')))
        }}
        className="flex h-[90vh] w-[94vw] max-w-[1600px] flex-col overflow-hidden rounded-xl border border-white/15 bg-[#171717] shadow-2xl"
        style={{ color: '#f5f5f5' }}>
        <div className="flex shrink-0 flex-wrap items-center gap-1 border-b border-white/10 px-3 py-2">
          <span className="mr-auto min-w-0 truncate text-[12px] text-white/80">{image.name || label}</span>
          <button type="button" className={buttonClass} aria-label={tr('이미지 축소')} onClick={() => changeZoom(1 / 1.25)} disabled={scale <= 0.1}>−</button>
          <output className="min-w-12 text-center text-[12px]" aria-label={tr('이미지 배율')}>{Math.round(scale * 100)}%</output>
          <button type="button" className={buttonClass} aria-label={tr('이미지 확대')} onClick={() => changeZoom(1.25)} disabled={scale >= 8}>＋</button>
          <button type="button" className={buttonClass} onClick={() => setZoom(1)}>100%</button>
          <button type="button" className={buttonClass} onClick={() => setZoom(null)}>{tr('화면에 맞춤')}</button>
          <button type="button" className={buttonClass} onClick={() => {
            void copyImageToClipboard(image.url).then(() => setCopied(true), () => setError(tr('이미지 복사에 실패했습니다.')))
          }}>{copied ? tr('복사됨') : tr('이미지 복사')}</button>
          <button ref={closeRef} type="button" className={buttonClass} onClick={onClose} aria-label={tr('이미지 미리보기 닫기')}>✕</button>
        </div>
        {error && <p className="px-3 py-2 text-[12px] text-red-300" role="alert">{error}</p>}
        <div ref={viewportRef} className="min-h-0 flex-1 overflow-auto overscroll-contain bg-black"
          style={{ cursor: scale > fit ? 'grab' : 'default', touchAction: 'none' }}
          onDoubleClick={() => setZoom(value => value === null ? Math.max(1, fit * 2) : null)}
          onPointerDown={event => {
            if (event.button !== 0 || scale <= fit) return
            event.preventDefault()
            drag.current = { x: event.clientX, y: event.clientY, left: event.currentTarget.scrollLeft, top: event.currentTarget.scrollTop }
            event.currentTarget.setPointerCapture(event.pointerId)
            event.currentTarget.style.cursor = 'grabbing'
          }}
          onPointerMove={event => {
            if (!drag.current) return
            event.currentTarget.scrollLeft = drag.current.left + drag.current.x - event.clientX
            event.currentTarget.scrollTop = drag.current.top + drag.current.y - event.clientY
          }}
          onLostPointerCapture={event => { drag.current = null; event.currentTarget.style.cursor = scale > fit ? 'grab' : 'default' }}
          onPointerUp={event => { if (event.currentTarget.hasPointerCapture(event.pointerId)) event.currentTarget.releasePointerCapture(event.pointerId) }}>
          <div className="flex min-h-full min-w-full items-center justify-center p-4" style={{ width: natural.width * scale + 32, height: natural.height * scale + 32 }}>
            <img src={image.url} alt={label} draggable={false} className="block max-w-none shrink-0 select-none"
              style={natural.width ? { width: natural.width * scale, height: natural.height * scale } : { maxWidth: '100%' }}
              onLoad={event => setNatural({ width: event.currentTarget.naturalWidth, height: event.currentTarget.naturalHeight })}
              onError={() => setError(tr('이미지를 불러올 수 없습니다.'))} />
          </div>
        </div>
      </div>
    </div>, document.body,
  )
}
