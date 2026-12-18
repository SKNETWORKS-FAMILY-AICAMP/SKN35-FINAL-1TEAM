import { type ReactNode } from 'react'
import { createPortal } from 'react-dom'
import { useDialog } from '../hooks/useDialog'

interface ModalProps {
  title: string
  onClose: () => void
  children: ReactNode
  width?: string
}

// 사이드바·패널의 backdrop-blur 가 fixed 기준을 바꾸므로 body 에 띄운다
function Modal({ title, onClose, children, width = 'max-w-md' }: ModalProps) {
  const dialogRef = useDialog(onClose)

  return createPortal(
    <div className="fixed inset-0 z-[60] flex items-end justify-center p-4 sm:items-center">
      <div className="absolute inset-0 bg-background-950/75 backdrop-blur-xs" onClick={onClose} />
      <div
        ref={(element) => { dialogRef.current = element }}
        tabIndex={-1}
        role="dialog"
        aria-modal="true"
        aria-label={title}
        className={`relative max-h-[calc(100dvh-2rem)] overflow-y-auto w-full ${width} rounded-lg border border-background-600/80 bg-background-900 p-5 shadow-panel`}
      >
        <div className="mb-4 flex items-center justify-between gap-3">
          <h3 className="text-title text-foreground-50">{title}</h3>
          <button
            type="button"
            onClick={onClose}
            aria-label="닫기"
            className="flex h-7 w-7 cursor-pointer items-center justify-center rounded-sm text-foreground-500 transition hover:bg-background-700/70 hover:text-foreground-100"
          >
            <i className="ri-close-line text-subtitle" />
          </button>
        </div>
        {children}
      </div>
    </div>,
    document.body,
  )
}

export default Modal
