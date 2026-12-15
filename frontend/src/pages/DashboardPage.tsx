import { useQuery } from '@tanstack/react-query'
import { Link } from 'react-router'

import { documentQueries } from '../api/documents'
import { notificationQueries } from '../api/notifications'
import {
  formatDate,
  PROJECT_STATUS_LABEL,
  projectQueries,
  type ProjectMetric,
} from '../api/project'
import MyTasks from '../components/MyTasks'
import RecentUpdates from '../components/RecentUpdates'
import { useCurrentUser } from '../hooks/useAuth'

const METRIC_LINKS: Partial<Record<ProjectMetric['key'], string>> = {
  headDocuments: '/documents',
  pendingApprovals: '/documents',
  confirmRate: '/notifications',
}

const SENT_PREVIEW = 5

function DashboardPage() {
  const { project } = useCurrentUser()
  const { data: documents = [] } = useQuery(documentQueries.list(project.project_id))
  // 팀 확인률은 백엔드 API가 없어 아직 목업 지표(/projects/{id}/metrics)에서 받는다
  const { data: metrics = [] } = useQuery(projectQueries.metrics(project.project_id))
  const approvalsQuery = useQuery(projectQueries.pendingApprovals(project.project_id))
  const approvals = approvalsQuery.data ?? []
  // 내가 제출해 승인된 변경과 영향 팀 확인 현황 (GET /notifications/sent, 알림 페이지 보낸 변경 탭과 같은 목록)
  const { data: sent = [] } = useQuery(notificationQueries.sent())
  const changes = sent.slice(0, SENT_PREVIEW)
  // 종 아이콘과 같은 미확인 조회 (GET /notifications?unread_only=true)
  const unreadQuery = useQuery(notificationQueries.unread())
  const unread = unreadQuery.data ?? []

  // HEAD 문서 수는 GET /documents 로, 승인 대기 수는 승인 대기 API로 센다
  // (GET /documents 에는 아직 승인 안 된 새 문서가 없어 pending 으로 세면 0이 된다)
  const computedMetrics: ProjectMetric[] = [
    {
      key: 'headDocuments',
      label: 'HEAD 문서',
      value: String(documents.length),
      unit: '건',
      hint: '',
    },
    {
      key: 'pendingApprovals',
      label: '승인 대기',
      value: String(approvals.length),
      unit: '건',
      hint: '',
    },
  ]
  const visibleMetrics = [...computedMetrics, ...metrics.filter((m) => m.key === 'confirmRate')]

  return (
    <div className="space-y-6 pb-12">
      {/* 머리: 프로젝트 이름 + 핵심 지표 (변경 제출 버튼은 상단 헤더에 이미 있다) */}
      <section className="flex animate-fade-up flex-col gap-5 xl:flex-row xl:items-end xl:justify-between">
        <div className="min-w-0">
          <p className="text-small text-foreground-500">
            {PROJECT_STATUS_LABEL[project.status]} · {formatDate(project.created_at)} 시작
          </p>
          <h1 className="mt-1 truncate text-[24px] font-semibold leading-tight tracking-[-0.02em] text-foreground-50">
            {project.name}
          </h1>
        </div>
        <div className="flex flex-wrap items-center gap-3">
          <dl className="flex flex-1 divide-x divide-background-700/70 rounded-md border border-background-700/70 bg-background-900/40 sm:flex-none">
            {visibleMetrics.map((metric) => (
              <Link
                key={metric.key}
                to={METRIC_LINKS[metric.key]!}
                className="flex min-w-0 flex-1 cursor-pointer flex-col px-4 py-2.5 transition first:rounded-l-md last:rounded-r-md hover:bg-background-800/60 sm:min-w-[112px]"
              >
                <dt className="truncate text-caption text-foreground-500">{metric.label}</dt>
                <dd className="mt-0.5 text-[22px] font-light leading-none tracking-[-0.03em] text-foreground-50">
                  {metric.value}
                  <span className="ml-1 text-small font-normal tracking-normal text-foreground-500">
                    {metric.unit}
                  </span>
                </dd>
              </Link>
            ))}
          </dl>
        </div>
      </section>

      <div className="grid grid-cols-1 gap-6 lg:grid-cols-12">
        <div className="space-y-6 lg:col-span-8">
          <MyTasks
            approvals={approvals}
            unread={unread}
            loading={approvalsQuery.isLoading || unreadQuery.isLoading}
            failed={approvalsQuery.isError || unreadQuery.isError}
            onRetry={() => {
              approvalsQuery.refetch()
              unreadQuery.refetch()
            }}
          />

          <section className="panel animate-fade-up p-5 md:p-6" aria-labelledby="sent-title">
            <div className="flex items-center justify-between gap-3">
              <h2 id="sent-title" className="text-subtitle font-semibold text-foreground-50">
                내가 보낸 변경
              </h2>
              <Link
                to="/notifications"
                className="flex cursor-pointer items-center gap-0.5 whitespace-nowrap text-small text-foreground-400 transition hover:text-primary-300"
              >
                전체 보기 <i className="ri-arrow-right-s-line" />
              </Link>
            </div>

            {changes.length === 0 ? (
              <p className="mt-4 text-body text-foreground-500">보낸 변경이 없습니다.</p>
            ) : (
              <ul className="mt-2">
                {changes.map((change) => {
                  // 수신자 없는 팀은 응답할 사람이 없어 분모에서 뺀다 (알림 페이지와 같은 기준)
                  const answerable = change.targetTeams.filter((t) => t.state !== 'none')
                  const doneCount = answerable.filter((t) => t.state === 'done').length
                  const allDone = change.status === '확인 완료'
                  const noReceiver = change.status === '수신자 없음'
                  const ratio = answerable.length > 0 ? doneCount / answerable.length : 0

                  return (
                    <li key={change.id} className="border-b border-background-800/70 last:border-0">
                      <Link
                        to={`/versions/${change.versionId}`}
                        className="group flex cursor-pointer flex-col gap-2 py-3.5 sm:flex-row sm:items-center sm:gap-6"
                      >
                        <span className="min-w-0 flex-1">
                          <span className="flex items-baseline gap-2">
                            <span className="truncate text-body text-foreground-100 transition group-hover:text-primary-200">
                              {change.doc}
                            </span>
                            <span className="shrink-0 text-small text-primary-300">
                              {change.version}
                            </span>
                            <span className="shrink-0 text-small text-foreground-600">
                              {change.time}
                            </span>
                          </span>
                          <span className="mt-0.5 block truncate text-small text-foreground-500">
                            {change.summary[0]}
                          </span>
                        </span>
                        <span className="flex shrink-0 items-center gap-3 sm:w-[168px]">
                          {noReceiver ? (
                            <span className="text-small text-foreground-500">수신자 없음</span>
                          ) : (
                            <>
                              <span
                                className="h-1.5 flex-1 overflow-hidden rounded-full bg-background-800"
                                aria-hidden
                              >
                                <span
                                  className={`block h-full rounded-full ${allDone ? 'bg-accent-400' : 'bg-primary-500'}`}
                                  style={{
                                    width: `${Math.round(ratio * 100)}%`,
                                  }}
                                />
                              </span>
                              <span
                                className={`w-12 text-right text-small tabular-nums ${allDone ? 'text-accent-400' : 'text-foreground-300'}`}
                              >
                                {allDone ? '완료' : `${doneCount}/${answerable.length}`}
                              </span>
                            </>
                          )}
                        </span>
                      </Link>
                    </li>
                  )
                })}
              </ul>
            )}
          </section>
        </div>

        <aside className="panel h-fit animate-fade-up p-5 md:p-6 lg:sticky lg:top-[96px] lg:col-span-4">
          <RecentUpdates projectId={project.project_id} limit={8} />
        </aside>
      </div>
    </div>
  )
}

export default DashboardPage
