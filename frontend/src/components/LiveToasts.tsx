import { useNavigate } from 'react-router'

import { NOTIFICATION_KIND_LABEL, type NotificationKind } from '../api/notifications'
import { projectNameOf, type Project } from '../api/project'
import { useCurrentUser } from '../hooks/useAuth'
import type { LiveToast } from '../hooks/useLiveToasts'

// 오른쪽 위(종 아이콘 아래) 실시간 알림 토스트. 누르면 그 문서나 알림 페이지로 간다
const KIND_ICON: Record<NotificationKind, { icon: string; className: string }> = {
  APPROVAL_REQUEST: {
    icon: 'ri-shield-check-line',
    className: 'bg-primary-500/15 text-primary-200',
  },
  APPROVAL_RESULT: {
    icon: 'ri-checkbox-circle-line',
    className: 'bg-accent-500/15 text-accent-300',
  },
  CHANGE: { icon: 'ri-git-commit-line', className: 'bg-background-700/80 text-foreground-200' },
  NEW_DOCUMENT: { icon: 'ri-file-add-line', className: 'bg-background-700/80 text-foreground-200' },
}

interface LiveToastsProps {
  items: LiveToast[]
  onDismiss: (id: string) => void
  onPause: (paused: boolean) => void
}

function content(toast: LiveToast, projects: Project[]) {
  if (toast.type === 'notification') {
    const n = toast.notification
    return {
      ...KIND_ICON[n.kind],
      label: [NOTIFICATION_KIND_LABEL[n.kind], projectNameOf(projects, n.projectId)]
        .filter(Boolean)
        .join(' · '),
      title: n.title,
      detail: n.summary[0] ?? '',
      href: n.href,
    }
  }
  if (toast.type === 'summary') {
    return {
      icon: 'ri-notification-3-line',
      className: 'bg-primary-500/15 text-primary-200',
      label: '새 알림',
      title: `새 알림 ${toast.count}건이 도착했습니다`,
      detail: '알림 페이지에서 한 번에 확인하세요.',
      href: '/notifications',
    }
  }
  return {
    icon: 'ri-alarm-warning-line',
    className: 'bg-amber-400/15 text-amber-300',
    label: '리마인드',
    title: `응답하지 않은 변경 알림 ${toast.count}건이 2일 지났습니다`,
    detail: '작업 필요 여부를 알려 주세요.',
    href: '/notifications',
  }
}

function LiveToasts({ items, onDismiss, onPause }: LiveToastsProps) {
  const navigate = useNavigate()
  const { projects } = useCurrentUser()
  if (items.length === 0) return null

  return (
    <section
      aria-label="새 알림"
      onMouseEnter={() => onPause(true)}
      onMouseLeave={() => onPause(false)}
      className="pointer-events-none fixed right-4 top-[76px] z-[60] flex w-[min(360px,calc(100vw-2rem))] flex-col gap-2 md:right-8"
    >
      {items.map((toast) => {
        const c = content(toast, projects)
        return (
          <div
            key={toast.id}
            role="status"
            aria-live="polite"
            className="layer pointer-events-auto flex animate-drawer-in items-start gap-3 rounded-md p-3 motion-reduce:animate-none"
          >
            <span
              aria-hidden
              className={`flex h-9 w-9 shrink-0 items-center justify-center rounded-sm ${c.className}`}
            >
              <i className={`${c.icon} text-lead`} />
            </span>
            <button
              type="button"
              onClick={() => {
                onDismiss(toast.id)
                onPause(false)
                navigate(c.href)
              }}
              className="min-w-0 flex-1 cursor-pointer text-left"
            >
              <span className="block text-caption text-foreground-500">{c.label}</span>
              <span className="mt-0.5 block truncate text-body font-medium text-foreground-50">
                {c.title}
              </span>
              {c.detail && (
                <span className="mt-0.5 block truncate text-small text-foreground-400">
                  {c.detail}
                </span>
              )}
            </button>
            <button
              type="button"
              aria-label="알림 닫기"
              onClick={() => onDismiss(toast.id)}
              className="-mr-1 -mt-1 flex h-7 w-7 shrink-0 cursor-pointer items-center justify-center rounded-sm text-foreground-500 transition hover:bg-background-800 hover:text-foreground-100"
            >
              <i className="ri-close-line text-body" />
            </button>
          </div>
        )
      })}
    </section>
  )
}

export default LiveToasts
