import { useEffect, useRef } from 'react'

const dialogs: HTMLElement[] = []
let previousOverflow = ''
const focusable = 'a[href], button:not([disabled]), input:not([disabled]), select:not([disabled]), textarea:not([disabled]), [tabindex]:not([tabindex="-1"])'

export function useDialog(onClose: () => void, open = true) {
  const dialogRef = useRef<HTMLElement>(null)
  const closeRef = useRef(onClose)
  useEffect(() => { closeRef.current = onClose }, [onClose])
  useEffect(() => {
    const dialog = dialogRef.current
    if (!open || !dialog) return
    const previousFocus = document.activeElement instanceof HTMLElement ? document.activeElement : null
    if (dialogs.length === 0) {
      previousOverflow = document.body.style.overflow
      document.body.style.overflow = 'hidden'
    }
    dialogs.push(dialog)
    const targets = () => [...dialog.querySelectorAll<HTMLElement>(focusable)].filter((el) =>
      el.tabIndex >= 0 && !el.matches(':disabled') && el.getClientRects().length > 0 && !el.closest('[inert]'))
    const items = targets()
    const first = items.find((element) => element.hasAttribute('data-autofocus')) ?? items[0] ?? dialog
    first.focus()
    const handleKey = (event: KeyboardEvent) => {
      if (dialogs.at(-1) !== dialog) return
      if (event.key === 'Escape') {
        event.preventDefault()
        event.stopImmediatePropagation()
        closeRef.current()
      } else if (event.key === 'Tab') {
        const items = targets()
        const index = items.indexOf(document.activeElement as HTMLElement)
        const next = event.shiftKey ? (index <= 0 ? items.at(-1) : undefined) : (index < 0 || index === items.length - 1 ? items[0] : undefined)
        if (next || items.length === 0) {
          event.preventDefault()
          const target = next ?? dialog
          target.focus()
        }
      }
    }
    window.addEventListener('keydown', handleKey, true)
    return () => {
      const wasTop = dialogs.at(-1) === dialog
      dialogs.splice(dialogs.indexOf(dialog), 1)
      window.removeEventListener('keydown', handleKey, true)
      if (dialogs.length === 0) document.body.style.overflow = previousOverflow
      if (wasTop && previousFocus?.isConnected) previousFocus.focus()
    }
  }, [open])
  return dialogRef
}
