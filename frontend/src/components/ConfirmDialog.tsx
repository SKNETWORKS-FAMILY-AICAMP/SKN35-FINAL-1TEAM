import type { ReactNode } from 'react'

import Modal from './Modal'

interface ConfirmDialogProps {
  title: string
  children: ReactNode
  confirmLabel: string
  // 되돌리기 어려운 동작(삭제·PM 넘기기)은 빨간 버튼
  danger?: boolean
  pending?: boolean
  confirmDisabled?: boolean
  error?: string
  onConfirm: () => void
  onClose: () => void
}

function ConfirmDialog({
  title,
  children,
  confirmLabel,
  danger = false,
  pending = false,
  confirmDisabled = false,
  error = '',
  onConfirm,
  onClose,
}: ConfirmDialogProps) {
  return (
    <Modal title={title} onClose={onClose}>
      <div className="space-y-4">
        <div className="text-small leading-relaxed text-foreground-400">{children}</div>
        {error && (
          <p role="alert" className="text-small text-red-300">
            {error}
          </p>
        )}
        <div className="flex justify-end gap-2">
          <button
            type="button"
            onClick={onClose}
            className="h-9 cursor-pointer rounded-md border border-background-600/70 px-4 text-body text-foreground-300 transition hover:text-foreground-100"
          >
            닫기
          </button>
          <button
            type="button"
            disabled={pending || confirmDisabled}
            onClick={onConfirm}
            className={`h-9 cursor-pointer whitespace-nowrap rounded-md px-4 text-body font-medium transition disabled:cursor-default disabled:opacity-60 ${
              danger
                ? 'bg-red-500/90 text-foreground-50 hover:bg-red-500'
                : 'bg-foreground-50 text-background-950 hover:bg-foreground-100'
            }`}
          >
            {pending ? '처리하는 중…' : confirmLabel}
          </button>
        </div>
      </div>
    </Modal>
  )
}

export default ConfirmDialog
