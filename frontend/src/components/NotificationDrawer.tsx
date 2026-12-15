import { useQuery } from '@tanstack/react-query'
import { useState } from 'react'
import { Link } from 'react-router'

import {
  NOTIFICATION_KIND_LABEL,
  notificationQueries,
  type NotificationKind,
} from '../api/notifications'
import Drawer from './Drawer'
import { QueryError, SkeletonRows } from './QueryState'

type Filter = 'all' | 'approval' | 'change'

const KIND_ICON: Record<NotificationKind, { icon: string; className: string }> = {
  APPROVAL_REQUEST: {
    icon: 'ri-shield-check-line',
    className: 'border-primary-500/30 bg-primary-500/10 text-primary-200',
  },
  APPROVAL_RESULT: {
    icon: 'ri-checkbox-circle-line',
    className: 'border-accent-500/30 bg-accent-500/10 text-accent-300',
  },
  CHANGE: {
    icon: 'ri-git-commit-line',
    className: 'border-background-600/80 bg-background-800/70 text-foreground-300',
  },
  NEW_DOCUMENT: {
    icon: 'ri-file-add-line',
    className: 'border-background-600/80 bg-background-800/70 text-foreground-300',
  },
  CHANGE_REQUEST: {
    icon: 'ri-chat-forward-line',
    className: 'border-amber-400/30 bg-amber-400/10 text-amber-300',
  },
}

const isApproval = (kind: NotificationKind) =>
  kind === 'APPROVAL_REQUEST' || kind === 'APPROVAL_RESULT'

interface NotificationDrawerProps {
  onClose: () => void
}

// 헤더 종 아이콘으로 여는 미확인 알림 사이드 패널. 응답(작업 필요/불필요)은 알림 화면에서 한다
function NotificationDrawer({ onClose }: NotificationDrawerProps) {
  const [filter, setFilter] = useState<Filter>('all')
  const unreadQuery = useQuery(notificationQueries.unread())
  const unread = unreadQuery.data ?? []

  const approvalCount = unread.filter((n) => isApproval(n.kind)).length
  const filters: { id: Filter; label: string; count: number }[] = [
    { id: 'all', label: '전체', count: unread.length },
    { id: 'approval', label: '승인', count: approvalCount },
    { id: 'change', label: '변경', count: unread.length - approvalCount },
  ]
  const items = unread.filter((n) =>
    filter === 'all' ? true : filter === 'approval' ? isApproval(n.kind) : !isApproval(n.kind),
  )

  return (
    <Drawer
      title="알림"
      onClose={onClose}
      headerExtra={
        unread.length > 0 && (
          <span className="rounded-full bg-red-500/15 px-2 py-0.5 text-caption font-medium text-red-300">
            미확인 {unread.length}
          </span>
        )
      }
      footer={
        <Link
          to="/notifications"
          onClick={onClose}
          className="flex h-9 cursor-pointer items-center justify-center gap-1 rounded-md border border-background-600/80 text-body text-foreground-200 transition hover:border-background-500 hover:bg-background-800/70 hover:text-foreground-50"
        >
          알림 전체 보기 <i className="ri-arrow-right-s-line" />
        </Link>
      }
    >
      <div role="tablist" aria-label="알림 종류" className="flex gap-1 px-5 pb-2 pt-4">
        {filters.map((f) => {
          const active = filter === f.id
          return (
            <button
              key={f.id}
              type="button"
              role="tab"
              aria-selected={active}
              onClick={() => setFilter(f.id)}
              className={`flex h-8 cursor-pointer items-center gap-1.5 rounded-full px-3 text-small transition ${active ? 'bg-primary-500/15 text-primary-200' : 'text-foreground-400 hover:bg-background-800/70 hover:text-foreground-100'}`}
            >
              {f.label}
              <span
                className={`tabular-nums ${active ? 'text-primary-300' : 'text-foreground-600'}`}
              >
                {f.count}
              </span>
            </button>
          )
        })}
      </div>

      {unreadQuery.isLoading && <SkeletonRows rows={4} className="px-5 pt-2" />}
      {unreadQuery.isError && (
        <div className="px-5 pt-2">
          <QueryError
            compact
            message="알림을 불러오지 못했습니다."
            onRetry={() => unreadQuery.refetch()}
          />
        </div>
      )}

      {!unreadQuery.isLoading && !unreadQuery.isError && items.length === 0 && (
        <div className="flex flex-col items-center px-5 py-16 text-center">
          <span className="flex h-11 w-11 items-center justify-center rounded-full border border-background-600/80 bg-background-800/60 text-foreground-500">
            <i className="ri-notification-off-line text-heading" />
          </span>
          <p className="mt-3 text-body text-foreground-400">확인할 알림이 없습니다.</p>
        </div>
      )}

      <ul className="px-3 pb-3">
        {items.map((n) => {
          const kind = KIND_ICON[n.kind]
          return (
            <li key={n.id}>
              <Link
                to={n.href}
                onClick={onClose}
                className="group flex cursor-pointer gap-3 rounded-md px-2 py-3 transition hover:bg-background-800/70"
              >
                <span
                  aria-hidden
                  className={`flex h-9 w-9 shrink-0 items-center justify-center rounded-md border ${kind.className}`}
                >
                  <i className={`${kind.icon} text-lead`} />
                </span>
                <span className="min-w-0 flex-1">
                  <span className="flex items-center gap-2">
                    <span className="text-caption text-foreground-500">
                      {NOTIFICATION_KIND_LABEL[n.kind]}
                    </span>
                    <span className="text-caption text-foreground-600">· {n.time}</span>
                    {n.overdue && (
                      <span className="ml-auto shrink-0 rounded-full border border-amber-400/30 bg-amber-400/10 px-1.5 text-caption text-amber-300">
                        2일 경과
                      </span>
                    )}
                  </span>
                  <span className="mt-0.5 block truncate text-body text-foreground-100 transition group-hover:text-primary-200">
                    {n.title}
                  </span>
                  {n.summary[0] && (
                    <span className="mt-0.5 block line-clamp-2 text-small leading-relaxed text-foreground-500">
                      {n.summary[0]}
                    </span>
                  )}
                </span>
              </Link>
            </li>
          )
        })}
      </ul>
    </Drawer>
  )
}

export default NotificationDrawer
