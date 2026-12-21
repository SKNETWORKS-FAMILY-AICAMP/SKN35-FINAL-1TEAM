import { type ReactNode } from 'react'
import { createPortal } from 'react-dom'
import { useDialog } from '../hooks/useDialog'

interface DrawerProps {
  title: string
  onClose: () => void
  children: ReactNode
  // 제목 줄 오른쪽 (건수·작은 버튼)
  headerExtra?: ReactNode
  // 아래 고정 영역 (전체 보기 등)
  footer?: ReactNode
  width?: string
}

// 오른쪽에서 밀려 나오는 사이드 패널. Modal 과 같이 body 에 띄운다
// (사이드바·패널의 backdrop-blur 가 fixed 기준을 바꾸기 때문)
function Drawer({
  title,
  onClose,
  children,
  headerExtra,
  footer,
  width = 'sm:w-[420px]',
}: DrawerProps) {
  const dialogRef = useDialog(onClose)

  return createPortal(
    <div className="fixed inset-0 z-[60]">
      <div
        className="absolute inset-0 animate-overlay-in bg-background-950/60 backdrop-blur-[2px] motion-reduce:animate-none"
        onClick={onClose}
      />
      <aside
        ref={(element) => { dialogRef.current = element }}
        tabIndex={-1}
        role="dialog"
        aria-modal="true"
        aria-label={title}
        className={`layer absolute right-0 top-0 flex h-full w-full animate-drawer-in flex-col rounded-l-lg border-r-0 motion-reduce:animate-none ${width}`}
      >
        <div className="flex h-16 shrink-0 items-center justify-between gap-3 border-b border-background-700/70 px-5">
          <div className="flex min-w-0 items-center gap-2">
            <h2 className="truncate text-subtitle font-semibold text-foreground-50">{title}</h2>
            {headerExtra}
          </div>
          <button
            type="button"
            onClick={onClose}
            aria-label="닫기"
            className="flex h-8 w-8 shrink-0 cursor-pointer items-center justify-center rounded-md text-foreground-500 transition hover:bg-background-700/70 hover:text-foreground-100"
          >
            <i className="ri-close-line text-subtitle" />
          </button>
        </div>
        <div className="min-h-0 flex-1 overflow-y-auto">{children}</div>
        {footer && (
          <div className="shrink-0 border-t border-background-700/70 px-5 py-3">{footer}</div>
        )}
      </aside>
    </div>,
    document.body,
  )
}

export default Drawer
