import { useQuery } from '@tanstack/react-query'
import { Link, Navigate } from 'react-router'

import { APPROVAL_POLICY_LABEL, REVIEW_MOCKED } from '../api/documents'
import { governanceQueries, type DocumentOverview, type TeamResponseCount } from '../api/governance'
import Badge from '../components/Badge'
import Page from '../components/Page'
import { QueryError, SkeletonRows } from '../components/QueryState'
import RecentUpdates from '../components/RecentUpdates'
import { useCurrentUser } from '../hooks/useAuth'

const DAY_MS = 24 * 60 * 60 * 1000

// 승인 대기 중이면 대기 버전을, 아니면 HEAD 를 연다 (목업은 문서 id 로 연다)
function overviewDocPath(doc: DocumentOverview): string | null {
  if (REVIEW_MOCKED) return `/documents/${doc.document_id}`
  const versionId = doc.pending_version_id ?? doc.head_version_id
  return versionId ? `/versions/${versionId}` : null
}

function waitingLabel(requestedAt: string | null): string | null {
  if (!requestedAt) return null
  const days = Math.floor((Date.now() - new Date(requestedAt).getTime()) / DAY_MS)
  return days < 1 ? '오늘 요청' : `${days}일째 대기`
}

// 마지막 변경 알림에 "작업 필요/불필요"로 응답한 인원 (열어 보기만 한 사람은 세지 않는다)
function ResponseCounts({ counts }: { counts: TeamResponseCount[] }) {
  if (counts.length === 0) return <span className="text-caption text-foreground-600">알림 전</span>
  return (
    <span className="flex flex-wrap gap-1">
      {counts.map((c) => (
        <span
          key={c.team}
          className={`rounded-full border px-2 py-0.5 text-caption ${c.responded === c.total ? 'border-accent-500/30 text-accent-300' : 'border-background-600/70 text-foreground-300'}`}
        >
          {c.team} {c.responded}/{c.total}
        </span>
      ))}
    </span>
  )
}

// PM·PMO 가 보는 프로젝트 전체 현황 (기획서 4-1 "PM과 PMO 팀").
// PM·PMO 는 업데이트 알림을 받지 않는 대신 여기서 문서·승인·응답 현황을 한 번에 본다
function OverviewPage() {
  const { project, can } = useCurrentUser()
  const {
    data: overview,
    isPending,
    isError,
    refetch,
  } = useQuery({
    ...governanceQueries.overview(project.project_id),
    enabled: can.viewOverview,
  })

  if (!can.viewOverview) return <Navigate to="/dashboard" replace />
  if (isPending) {
    return (
      <Page title="전체 현황">
        <SkeletonRows rows={6} className="panel p-5" />
      </Page>
    )
  }
  if (isError) {
    return (
      <Page title="전체 현황">
        <QueryError message="전체 현황을 불러오지 못했습니다." onRetry={() => refetch()} />
      </Page>
    )
  }

  const { stats } = overview
  const statCards = [
    {
      label: '승인된 HEAD 문서',
      value: stats.head_documents,
      unit: '건',
      tone: 'text-foreground-50',
    },
    {
      label: '승인 대기',
      value: stats.pending_approvals,
      unit: '건',
      hint:
        stats.avg_approval_days === null
          ? '처리한 승인 없음'
          : `평균 처리 ${stats.avg_approval_days}일`,
      tone: 'text-foreground-50',
    },
    {
      label: '미응답 변경 알림',
      value: stats.unread_alerts,
      unit: '건',
      hint: `2일 지나 리마인드 ${stats.overdue_alerts}건`,
      tone: stats.unread_alerts > 0 ? 'text-amber-300' : 'text-foreground-50',
    },
  ]

  return (
    <Page title="전체 현황">
      <section className="grid grid-cols-1 gap-3 sm:grid-cols-3">
        {statCards.map((card) => (
          <div key={card.label} className="panel-flat px-4 py-4">
            <p className="text-small text-foreground-400">{card.label}</p>
            <p className={`stat-value mt-2 text-heading leading-none ${card.tone}`}>
              {card.value}
              <span className="ml-1 text-body text-foreground-500">{card.unit}</span>
            </p>
            {card.hint && <p className="mt-1.5 text-caption text-foreground-500">{card.hint}</p>}
          </div>
        ))}
      </section>

      <div className="grid grid-cols-1 gap-5 xl:grid-cols-[minmax(0,1fr)_360px]">
        <div className="space-y-5">
          <section className="panel overflow-hidden">
            <div className="flex items-center justify-between border-b border-background-700/60 px-5 py-4">
              <h2 className="text-subtitle font-semibold text-foreground-50">문서 현황</h2>
              <span className="text-caption text-foreground-500">
                팀별 응답은 마지막 변경 알림 기준
              </span>
            </div>
            <div className="overflow-x-auto">
              <table className="w-full min-w-[720px] text-left">
                <thead>
                  <tr className="border-b border-background-700/60 text-caption text-foreground-500">
                    <th className="px-5 py-2.5 font-normal">문서</th>
                    <th className="px-3 py-2.5 font-normal">상태</th>
                    <th className="whitespace-nowrap px-3 py-2.5 font-normal">승인 설정</th>
                    <th className="px-5 py-2.5 font-normal">팀별 응답</th>
                  </tr>
                </thead>
                <tbody>
                  {overview.documents.length === 0 && (
                    <tr>
                      <td
                        colSpan={4}
                        className="px-5 py-10 text-center text-body text-foreground-500"
                      >
                        아직 올라온 문서가 없습니다.
                      </td>
                    </tr>
                  )}
                  {overview.documents.map((doc) => {
                    const path = overviewDocPath(doc)
                    const waiting = waitingLabel(doc.requested_at)
                    return (
                      <tr
                        key={doc.document_id}
                        className="border-b border-background-800/70 last:border-0"
                      >
                        <td className="px-5 py-3 align-top">
                          {path ? (
                            <Link
                              to={path}
                              className="text-body text-foreground-100 transition hover:text-primary-300"
                            >
                              {doc.name}
                            </Link>
                          ) : (
                            <span className="text-body text-foreground-100">{doc.name}</span>
                          )}
                          <p className="text-caption text-foreground-500">
                            {doc.team} ·{' '}
                            {doc.head_version === null ? '첫 제출' : `HEAD v${doc.head_version}`}
                          </p>
                        </td>
                        <td className="px-3 py-3 align-top">
                          {doc.state === 'PENDING_APPROVAL' ? (
                            <span className="flex flex-col items-start gap-0.5">
                              <Badge tone="warning" dot>
                                v{(doc.head_version ?? 0) + 1} 승인 대기
                              </Badge>
                              <span className="text-caption text-foreground-500">
                                승인권자 {doc.approver}
                                {waiting && ` · ${waiting}`}
                              </span>
                            </span>
                          ) : (
                            <Badge tone="accent">HEAD 반영</Badge>
                          )}
                        </td>
                        <td className="whitespace-nowrap px-3 py-3 align-top text-small text-foreground-300">
                          {APPROVAL_POLICY_LABEL[doc.approval_policy]}
                        </td>
                        <td className="px-5 py-3 align-top">
                          <ResponseCounts counts={doc.read_counts} />
                        </td>
                      </tr>
                    )
                  })}
                </tbody>
              </table>
            </div>
          </section>

          <section className="panel overflow-hidden">
            <div className="border-b border-background-700/60 px-5 py-4">
              <h2 className="text-subtitle font-semibold text-foreground-50">팀 현황</h2>
            </div>
            <div className="overflow-x-auto">
              <table className="w-full min-w-[480px] text-left">
                <thead>
                  <tr className="border-b border-background-700/60 text-caption text-foreground-500">
                    <th className="px-5 py-2.5 font-normal">팀</th>
                    <th className="px-3 py-2.5 font-normal">문서</th>
                    <th className="px-5 py-2.5 font-normal">미응답</th>
                  </tr>
                </thead>
                <tbody>
                  {overview.teams.map((team) => (
                    <tr
                      key={team.project_team_id}
                      className="border-b border-background-800/70 last:border-0"
                    >
                      <td className="px-5 py-3 align-top">
                        <p className="text-body text-foreground-100">{team.name}</p>
                        <p className="text-caption text-foreground-500">
                          PL {team.leader_names.join(', ') || '미정'} · {team.member_count}명
                        </p>
                      </td>
                      <td className="px-3 py-3 align-top text-body text-foreground-300">
                        {team.document_count}
                      </td>
                      <td className="px-5 py-3 align-top">
                        <span
                          className={`text-body ${team.unread_alerts > 0 ? 'text-amber-300' : 'text-foreground-500'}`}
                        >
                          {team.unread_alerts}
                        </span>
                      </td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>
          </section>
        </div>

        <aside className="panel h-fit p-5 xl:sticky xl:top-[96px]">
          <RecentUpdates projectId={project.project_id} />
        </aside>
      </div>
    </Page>
  )
}

export default OverviewPage
