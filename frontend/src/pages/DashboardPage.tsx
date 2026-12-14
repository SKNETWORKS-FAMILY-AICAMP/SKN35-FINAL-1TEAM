import { useQuery } from '@tanstack/react-query'
import { useState } from 'react'
import { Link } from 'react-router'

import { documentQueries } from '../api/documents'
import { formatUnreadCount, notificationQueries } from '../api/notifications'
import {
  formatDate,
  PROJECT_STATUS_LABEL,
  projectQueries,
  type ProjectMetric,
} from '../api/project'
import RecentUpdates from '../components/RecentUpdates'
import { useCurrentUser } from '../hooks/useAuth'

const METRIC_LINKS: Partial<Record<ProjectMetric['key'], string>> = {
  headDocuments: '/documents',
  pendingApprovals: '/documents',
  confirmRate: '/notifications',
}

const RECENT_DAYS = 7
const SENT_PREVIEW = 5
const DAY_MS = 24 * 60 * 60 * 1000

function DashboardPage() {
  const { project } = useCurrentUser()
  const { data: documents = [] } = useQuery(documentQueries.list(project.project_id))
  // 팀 확인률은 백엔드 API가 없어 아직 목업 지표(/projects/{id}/metrics)에서 받는다
  const { data: metrics = [] } = useQuery(projectQueries.metrics(project.project_id))
  const { data: approvals = [] } = useQuery(projectQueries.pendingApprovals(project.project_id))
  // 내가 제출해 승인된 변경과 영향 팀 확인 현황 (GET /notifications/sent, 알림 페이지 보낸 변경 탭과 같은 목록)
  const { data: sent = [] } = useQuery(notificationQueries.sent())
  const changes = sent.slice(0, SENT_PREVIEW)
  // 종 아이콘과 같은 미확인 조회 (GET /notifications?unread_only=true)
  const { data: unread = [] } = useQuery(notificationQueries.unread())

  // HEAD 문서 수는 GET /documents 로, 승인 대기 수는 아래 목록과 같은 승인 대기 API로 센다
  const [since] = useState(() => Date.now() - RECENT_DAYS * DAY_MS)
  const recentCount = documents.filter((d) => d.updatedAtTime >= since).length
  // GET /documents 에는 아직 승인 안 된 새 문서가 없어 pending 으로 세면 0이 된다
  const pendingCount = approvals.length
  const computedMetrics: ProjectMetric[] = [
    {
      key: 'headDocuments',
      label: '승인된 HEAD 문서',
      value: String(documents.length),
      unit: '건',
      hint: `최근 ${RECENT_DAYS}일 ${recentCount}건 반영`,
    },
    {
      key: 'pendingApprovals',
      label: '승인 대기',
      value: String(pendingCount),
      unit: '건',
      hint: '승인 요청이 걸린 문서',
    },
  ]
  const visibleMetrics = [
    ...computedMetrics,
    ...metrics.filter((m) => m.key === 'confirmRate'),
  ]
  const unreadCount = formatUnreadCount(unread.length)

  return (
    <div className="mx-auto w-full max-w-[1120px] space-y-16 pb-16 md:space-y-20">
      <section className="animate-fade-up">
        <p className="overline">
          {project.name} · {PROJECT_STATUS_LABEL[project.status]} · {formatDate(project.created_at)}{' '}
          시작
        </p>
        <div className="mt-6 flex flex-col gap-8 lg:flex-row lg:items-end lg:justify-between">
          <div>
            <h1 className="text-[34px] font-light leading-[1.1] tracking-[-0.035em] text-foreground-50 md:text-[46px]">
              {project.name}
            </h1>
            <p className="mt-4 max-w-md text-subtitle leading-[1.85] text-foreground-400">
              승인된 산출물만 기준(HEAD)이 되고, 확정된 변경은 영향 팀에 세 줄로 전달됩니다.
            </p>
          </div>
          <div className="flex flex-wrap items-center gap-2">
            <Link
              to="/documents"
              className="flex h-10 cursor-pointer items-center whitespace-nowrap rounded-[3px] border border-background-600/80 px-4 text-body text-foreground-200 transition hover:border-background-500 hover:bg-background-800/60"
            >
              기준 문서
            </Link>
            <Link
              to="/submit"
              className="flex h-10 cursor-pointer items-center whitespace-nowrap rounded-[3px] bg-foreground-50 px-4 text-body font-medium text-background-950 transition hover:bg-foreground-100"
            >
              변경 제출
            </Link>
          </div>
        </div>
      </section>

      <section
        className={`grid grid-cols-1 gap-px overflow-hidden rounded-[3px] border border-background-700/70 bg-background-700/70 ${visibleMetrics.length >= 3 ? 'sm:grid-cols-3' : 'sm:grid-cols-2'}`}
      >
        {visibleMetrics.map((metric, i) => (
          <Link
            key={metric.key}
            to={METRIC_LINKS[metric.key]!}
            style={{ animationDelay: `${i * 70}ms` }}
            className="animate-fade-up cursor-pointer bg-background-950/70 px-6 py-8 transition hover:bg-background-900/70 md:px-7 md:py-10"
          >
            <p className="text-small uppercase tracking-[0.18em] text-foreground-500">
              {metric.label}
            </p>
            <p className="mt-5 text-[46px] font-light leading-none tracking-[-0.05em] text-foreground-50 md:text-[54px]">
              {metric.value}
              <span className="ml-1.5 text-lead font-normal tracking-normal text-foreground-500">
                {metric.unit}
              </span>
            </p>
            <p className="mt-4 text-body text-foreground-500">{metric.hint}</p>
          </Link>
        ))}
      </section>

      <section>
        <div className="flex flex-wrap items-end justify-between gap-3 border-b border-background-700/60 pb-5">
          <div>
            <h2 className="text-heading font-normal tracking-[-0.02em] text-foreground-50">
              내가 보낸 변경
            </h2>
            <p className="mt-2 text-body text-foreground-500">
              내가 제출해 승인된 변경이 영향 팀에 발송된 뒤의 확인 현황입니다.
            </p>
          </div>
          <Link
            to="/notifications"
            className="flex cursor-pointer items-center gap-1 whitespace-nowrap text-body text-foreground-400 transition hover:text-primary-300"
          >
            알림 전체 <i className="ri-arrow-right-line" />
          </Link>
        </div>

        <div>
          {changes.length === 0 && (
            <p className="py-7 text-body text-foreground-500">
              아직 보낸 변경이 없습니다. 다른 팀 변경은 아래 최근 업데이트에서 봅니다.
            </p>
          )}
          {changes.map((change) => {
            // 수신자 없는 팀은 응답할 사람이 없어 분모에서 뺀다 (알림 페이지와 같은 기준)
            const answerable = change.targetTeams.filter((t) => t.state !== 'none')
            const doneCount = answerable.filter((t) => t.state === 'done').length
            const allDone = change.status === '확인 완료'

            return (
              <article
                key={change.id}
                className="group flex flex-col gap-4 border-b border-background-800/70 py-7 transition last:border-0 md:flex-row md:items-center md:justify-between md:gap-8"
              >
                <div className="min-w-0 md:flex-1">
                  <div className="flex flex-wrap items-center gap-2.5">
                    <Link
                      to={`/versions/${change.versionId}`}
                      className="cursor-pointer truncate text-subtitle text-foreground-100 transition hover:text-primary-300"
                    >
                      {change.doc}
                    </Link>
                    <span className="text-small text-primary-300">{change.version}</span>
                    <span className="text-small text-foreground-600">{change.time}</span>
                  </div>
                  <p className="mt-2.5 line-clamp-1 text-lead leading-relaxed text-foreground-400">
                    {change.summary[0]}
                  </p>
                </div>
                <div className="flex shrink-0 items-center gap-6">
                  <div className="flex flex-col items-end gap-1">
                    <span
                      className={`text-body ${allDone ? 'text-accent-400' : 'text-foreground-400'}`}
                    >
                      {change.status === '수신자 없음'
                        ? '수신자 없음'
                        : `확인 ${doneCount} / ${answerable.length}`}
                    </span>
                    <span className="text-small text-foreground-600">
                      영향 팀 {change.targetTeams.length}
                    </span>
                  </div>
                  <Link
                    to={`/versions/${change.versionId}`}
                    className="flex h-8 cursor-pointer items-center gap-1 whitespace-nowrap rounded-[3px] border border-background-700/80 px-3 text-small text-foreground-300 transition group-hover:border-background-500 hover:text-foreground-50"
                  >
                    변경 보기 <i className="ri-arrow-right-s-line text-lead" />
                  </Link>
                </div>
              </article>
            )
          })}
        </div>
      </section>

      <RecentUpdates projectId={project.project_id} className="max-w-3xl" />

      <section className="max-w-3xl">
        <div className="flex items-baseline justify-between gap-3">
          <h2 className="text-title font-normal tracking-[-0.02em] text-foreground-50">
            승인 대기
          </h2>
          <span className="text-small text-foreground-500">{approvals.length}건</span>
        </div>
        <ul className="mt-3">
          {approvals.map((approval) => (
            <li key={approval.id} className="border-b border-background-800/70 last:border-0">
              <Link
                to={`/versions/${approval.versionId}`}
                className="flex cursor-pointer items-center justify-between gap-4 py-4 transition hover:text-primary-200"
              >
                <span className="min-w-0">
                  <span className="block truncate text-lead text-foreground-200">
                    {approval.doc} <span className="text-foreground-600">{approval.version}</span>
                  </span>
                  <span className="mt-1 block truncate text-small text-foreground-600">
                    {approval.submitter} · {approval.team} · {approval.time}
                  </span>
                </span>
                <i className="ri-arrow-right-s-line shrink-0 text-subtitle text-foreground-600" />
              </Link>
            </li>
          ))}
        </ul>
        <p className="mt-4 text-small text-foreground-600">
          미확인 알림 {unreadCount}건 · 승인 대기 문서는 승인권자만 처리할 수 있습니다.
        </p>
      </section>
    </div>
  )
}

export default DashboardPage
