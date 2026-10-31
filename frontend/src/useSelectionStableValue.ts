import { useEffect, useReducer, useRef, type RefObject } from 'react'

/** Updating a selected text node resets Chromium's native selection. Hold the
 * displayed message while dragging/copying, then show the latest streamed value.
 */
export function useSelectionStableValue<T>(value: T, rootRef: RefObject<HTMLElement | null>): T {
  const displayed = useRef(value)
  const held = useRef(false)
  const [, refresh] = useReducer(count => count + 1, 0)
  if (!held.current) displayed.current = value

  useEffect(() => {
    const root = rootRef.current
    if (!root) return
    let dragging = false
    const selected = () => {
      const selection = window.getSelection()
      return Boolean(selection?.rangeCount && !selection.isCollapsed && selection.getRangeAt(0).intersectsNode(root))
    }
    const resume = () => {
      if (!held.current) return
      held.current = false
      refresh()
    }
    const start = (event: PointerEvent) => {
      if (event.button !== 0 || (event.target instanceof Element && event.target.closest('button'))) return
      dragging = true
      held.current = true
    }
    const end = () => {
      dragging = false
      if (!selected()) resume()
    }
    const change = () => {
      if (selected()) held.current = true
      else if (!dragging) resume()
    }
    root.addEventListener('pointerdown', start)
    window.addEventListener('pointerup', end)
    window.addEventListener('pointercancel', end)
    window.addEventListener('blur', end)
    document.addEventListener('selectionchange', change)
    return () => {
      root.removeEventListener('pointerdown', start)
      window.removeEventListener('pointerup', end)
      window.removeEventListener('pointercancel', end)
      window.removeEventListener('blur', end)
      document.removeEventListener('selectionchange', change)
    }
  }, [rootRef])
  return displayed.current
}
