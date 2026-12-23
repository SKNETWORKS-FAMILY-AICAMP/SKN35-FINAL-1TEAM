import { useState } from 'react'
import { Link } from 'react-router'

import type { ReceivedNotification } from '../api/notifications'
import { projectNameOf, type PendingApproval } from '../api/project'
import { useCurrentUser } from '../hooks/useAuth'
import { QueryError, SkeletonRows } from './QueryState'
import SegmentedTabs from './SegmentedTabs'

const PREVIEW = 6

interface MyTasksProps {
  approvals: PendingApproval[] // 내가 승인권자로 지정된 승인 대기 (GET /documents/approval-request/{project_id})
  unread: ReceivedNotification[] // 미확인 알림 (승인 요청 알림은 위 목록과 겹쳐 뺀다)
  loading?: boolean
  failed?: boolean
  onRetry?: () => void
}

type TaskKind = 'approve' | 'check'
type Tab = 'all' | TaskKind

interface TaskRow {
  key: string
  kind: TaskKind
  href: string
  title: string
  meta: string
  overdue?: boolean
}

const KIND_BADGE: Record<TaskKind, { label: string; className: string; icon: string }> = {
  approve: {
    label: '승인',
    className: 'border-primary-500/30 bg-primary-500/10 text-primary-200',
    icon: 'ri-shield-check-line',
  },
  check: {
    label: '확인',
    className: 'border-background-600/80 bg-background-800/60 text-foreground-300',
    icon: 'ri-notification-3-line',
  },
}

// 대시보드 "내 할 일": 내가 처리해야 끝나는 일만 한 목록에 모으고 탭으로 거른다
function MyTasks({ approvals, unread, loading = false, failed = false, onRetry }: MyTasksProps) {
  const { projects } = useCurrentUser()
  const [tab, setTab] = useState<Tab>('all')
  const toCheck = unread.filter((n) => n.kind !== 'APPROVAL_REQUEST')

  const approvalRows: TaskRow[] = approvals.map((a) => ({
    key: `a-${a.id}`,
    kind: 'approve',
    href: `/versions/${a.versionId}`,
    title: `${a.doc} ${a.version}`.trim(),
    meta: `${a.submitter} · ${a.team} · ${a.time}`,
  }))
  const checkRows: TaskRow[] = toCheck.map((n) => ({
    key: `c-${n.id}`,
    kind: 'check',
    href: n.href,
    title: n.title,
    // 확인할 알림은 모든 프로젝트 것이 섞여 있어 어느 프로젝트인지 앞에 적는다
    meta: [projectNameOf(projects, n.projectId), n.summary[0], n.time].filter(Boolean).join(' · '),
    overdue: n.overdue,
  }))

  const tabs: { id: Tab; label: string; count: number }[] = [
    { id: 'all', label: '전체', count: approvalRows.length + checkRows.length },
    { id: 'approve', label: '승인', count: approvalRows.length },
    { id: 'check', label: '확인', count: checkRows.length },
  ]
  const rows =
    tab === 'approve' ? approvalRows : tab === 'check' ? checkRows : [...approvalRows, ...checkRows]
  const visible = rows.slice(0, PREVIEW)

  return (
    <section aria-labelledby="my-tasks-title" className="panel animate-fade-up p-5 md:p-6">
      <div className="flex flex-wrap items-center justify-between gap-3">
        <h2 id="my-tasks-title" className="text-subtitle font-semibold text-foreground-50">
          내 할 일
        </h2>
        <SegmentedTabs items={tabs} value={tab} onChange={setTab} label="할 일 종류" />
      </div>
      <p className="mt-1 text-caption text-foreground-500">
        승인은 이 프로젝트, 확인은 참여 중인 모든 프로젝트 기준입니다.
      </p>

      {loading && <SkeletonRows rows={3} className="mt-4" />}
      {failed && !loading && (
        <QueryError compact message="할 일 목록을 불러오지 못했습니다." onRetry={onRetry} />
      )}
      {!loading && !failed && (
        <>
          {visible.length === 0 ? (
            <p className="mt-4 text-body text-foreground-500">처리할 일이 없습니다.</p>
          ) : (
            <ul className="mt-2">
              {visible.map((row) => {
                const badge = KIND_BADGE[row.kind]
                return (
                  <li key={row.key} className="border-b border-background-800/70 last:border-0">
                    <Link
                      to={row.href}
                      className="group flex cursor-pointer items-center gap-3 py-3"
                    >
                      <span
                        className={`flex h-8 w-8 shrink-0 items-center justify-center rounded-md border ${badge.className}`}
                        aria-hidden
                      >
                        <i className={`${badge.icon} text-lead`} />
                      </span>
                      <span className="min-w-0 flex-1">
                        <span className="block truncate text-body text-foreground-100 transition group-hover:text-primary-200">
                          {row.title}
                        </span>
                        <span className="mt-0.5 block truncate text-small text-foreground-500">
                          {row.meta}
                        </span>
                      </span>
                      {row.overdue && (
                        <span className="shrink-0 rounded-full border border-amber-400/30 bg-amber-400/10 px-2 py-0.5 text-caption text-amber-300">
                          2일 경과
                        </span>
                      )}
                      <span
                        className={`shrink-0 rounded-full border px-2 py-0.5 text-caption ${badge.className}`}
                      >
                        {badge.label}
                      </span>
                    </Link>
                  </li>
                )
              })}
            </ul>
          )}
          {rows.length > PREVIEW && (
            <Link
              to="/notifications"
              className="mt-3 flex cursor-pointer items-center justify-center gap-0.5 rounded-md py-2 text-small text-foreground-400 transition hover:bg-background-800/60 hover:text-primary-300"
            >
              {rows.length - PREVIEW}건 더 보기 <i className="ri-arrow-right-s-line" />
            </Link>
          )}
        </>
      )}
    </section>
  )
}

export default MyTasks
