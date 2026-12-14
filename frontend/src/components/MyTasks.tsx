import { Link } from 'react-router'

import type { ReceivedNotification } from '../api/notifications'
import type { PendingApproval } from '../api/project'
import { QueryError, SkeletonRows } from './QueryState'

const PREVIEW = 5

interface MyTasksProps {
  approvals: PendingApproval[] // 내가 승인권자로 지정된 승인 대기 (GET /documents/approval-request/{project_id})
  unread: ReceivedNotification[] // 미확인 알림 (승인 요청 알림은 위 목록과 겹쳐 뺀다)
  loading?: boolean
  failed?: boolean
  onRetry?: () => void
}

interface TaskRow {
  key: string
  href: string
  title: string
  meta: string
  overdue?: boolean
}

function TaskColumn({
  title,
  icon,
  rows,
  total,
  moreHref,
  empty,
}: {
  title: string
  icon: string
  rows: TaskRow[]
  total: number
  moreHref: string
  empty: string
}) {
  return (
    <div className="bg-background-950/70 px-6 py-6 md:px-7">
      <div className="flex items-center justify-between gap-3">
        <h3 className="flex items-center gap-2 text-subtitle text-foreground-100">
          <i className={`${icon} text-lead text-foreground-500`} />
          {title}
          <span
            className={`rounded-full px-2 py-0.5 text-caption ${total > 0 ? 'bg-primary-500/15 text-primary-200' : 'bg-background-800 text-foreground-500'}`}
          >
            {total}
          </span>
        </h3>
        {total > PREVIEW && (
          <Link
            to={moreHref}
            className="whitespace-nowrap text-small text-foreground-400 transition hover:text-primary-300"
          >
            전체 {total}건 보기
          </Link>
        )}
      </div>
      {rows.length === 0 ? (
        <p className="mt-4 text-body text-foreground-500">{empty}</p>
      ) : (
        <ul className="mt-3">
          {rows.map((row) => (
            <li key={row.key} className="border-b border-background-800/70 last:border-0">
              <Link
                to={row.href}
                className="group flex cursor-pointer items-center justify-between gap-3 py-3"
              >
                <span className="min-w-0">
                  <span className="block truncate text-body text-foreground-200 transition group-hover:text-primary-200">
                    {row.title}
                  </span>
                  <span className="mt-0.5 flex items-center gap-2 truncate text-small text-foreground-600">
                    {row.overdue && (
                      <span className="shrink-0 rounded-sm bg-amber-400/15 px-1.5 text-caption text-amber-300">
                        2일 경과
                      </span>
                    )}
                    <span className="truncate">{row.meta}</span>
                  </span>
                </span>
                <i className="ri-arrow-right-s-line shrink-0 text-subtitle text-foreground-600" />
              </Link>
            </li>
          ))}
        </ul>
      )}
    </div>
  )
}

// 대시보드 맨 위 "내가 할 일": 내가 처리해야 끝나는 일만 모은다
function MyTasks({ approvals, unread, loading = false, failed = false, onRetry }: MyTasksProps) {
  const toCheck = unread.filter((n) => n.kind !== 'APPROVAL_REQUEST')
  const total = approvals.length + toCheck.length

  const approvalRows: TaskRow[] = approvals.slice(0, PREVIEW).map((a) => ({
    key: a.id,
    href: `/versions/${a.versionId}`,
    title: `${a.doc} ${a.version}`.trim(),
    meta: `${a.submitter} · ${a.team} · ${a.time}`,
  }))
  const checkRows: TaskRow[] = toCheck.slice(0, PREVIEW).map((n) => ({
    key: n.id,
    href: n.href,
    title: n.title,
    meta: `${n.summary[0] ?? ''}${n.summary[0] ? ' · ' : ''}${n.time}`,
    overdue: n.overdue,
  }))

  return (
    <section aria-labelledby="my-tasks-title" className="animate-fade-up">
      <div className="flex items-baseline justify-between gap-3">
        <h2
          id="my-tasks-title"
          className="text-heading font-normal tracking-[-0.02em] text-foreground-50"
        >
          내가 할 일
        </h2>
        {!loading && !failed && (
          <span className="text-small text-foreground-500">
            {total > 0 ? `처리할 일 ${total}건` : '처리할 일이 없습니다'}
          </span>
        )}
      </div>
      {loading && <SkeletonRows rows={2} className="mt-4" />}
      {failed && !loading && (
        <QueryError compact message="할 일 목록을 불러오지 못했습니다." onRetry={onRetry} />
      )}
      {!loading && !failed && (
        <div className="mt-4 grid grid-cols-1 gap-px overflow-hidden rounded-[3px] border border-background-700/70 bg-background-700/70 md:grid-cols-2">
          <TaskColumn
            title="승인할 요청"
            icon="ri-shield-check-line"
            rows={approvalRows}
            total={approvals.length}
            moreHref="/notifications"
            empty="나에게 온 승인 요청이 없습니다."
          />
          <TaskColumn
            title="확인할 변경"
            icon="ri-notification-3-line"
            rows={checkRows}
            total={toCheck.length}
            moreHref="/notifications"
            empty="확인하지 않은 변경 알림이 없습니다."
          />
        </div>
      )}
    </section>
  )
}

export default MyTasks
