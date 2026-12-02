import { useQuery } from '@tanstack/react-query'
import { Link, Navigate } from 'react-router'

import { APPROVAL_POLICY_LABEL } from '../api/documents'
import {
  governanceQueries,
  type TeamReadCount,
  type UpdateItem,
} from '../api/governance'
import Badge, { type BadgeTone } from '../components/Badge'
import { useCurrentUser } from '../hooks/useAuth'

const UPDATE_KIND: Record<UpdateItem['kind'], { label: string; tone: BadgeTone }> = {
  APPROVED: { label: '승인 반영', tone: 'accent' },
  AUTO_MINOR: { label: '자동 반영(경미)', tone: 'neutral' },
  NEW_DOCUMENT: { label: '새 문서', tone: 'primary' },
  ROLLBACK: { label: '롤백', tone: 'warning' },
  CHANGE_REQUEST: { label: '변경 요청', tone: 'warning' },
}

function ReadCounts({ counts }: { counts: TeamReadCount[] }) {
  if (counts.length === 0) return <span className="text-caption text-foreground-600">알림 전</span>
  return (
    <span className="flex flex-wrap gap-1">
      {counts.map((c) => (
        <span
          key={c.team}
          className={`rounded-full border px-2 py-0.5 text-caption ${c.read === c.total ? 'border-accent-500/30 text-accent-300' : 'border-background-600/70 text-foreground-300'}`}
        >
          {c.team} {c.read}/{c.total}
        </span>
      ))}
    </span>
  )
}

// PM·PMO 가 보는 프로젝트 전체 현황 (기획서 4-1 "PM과 PMO 팀")
function OverviewPage() {
  const { project, can } = useCurrentUser()
  const { data: overview } = useQuery({
    ...governanceQueries.overview(project.project_id),
    enabled: can.viewOverview,
  })

  if (!can.viewOverview) return <Navigate to="/dashboard" replace />
  if (!overview) return null

  const { stats } = overview
  const statCards = [
    { label: '승인된 HEAD 문서', value: stats.head_documents, unit: '건', tone: 'text-foreground-50' },
    { label: '승인 대기', value: stats.pending_approvals, unit: '건', hint: `평균 ${stats.avg_approval_days}일`, tone: 'text-foreground-50' },
    { label: '미확인 알림', value: stats.unread_alerts, unit: '건', hint: `2일 경과 ${stats.overdue_alerts}건`, tone: 'text-amber-300' },
    { label: '열린 변경 요청', value: stats.open_change_requests, unit: '건', tone: 'text-primary-300' },
  ]

  return (
    <div className="mx-auto w-full max-w-[1280px] space-y-10 pb-16">
      <section className="animate-fade-up">
        <p className="overline">{project.name} · 전체 현황</p>
        <h1 className="mt-4 text-[30px] font-light leading-[1.15] tracking-[-0.03em] text-foreground-50 md:text-[38px]">
          프로젝트 전체 현황
        </h1>
        <p className="mt-3 max-w-2xl text-lead leading-[1.8] text-foreground-400">
          PM·PMO는 모든 팀과 문서의 진행 상황을 봅니다. 승인권자로 지정된 건이 아니면 확인 응답이
          필요 없는 업데이트 알림으로 받습니다.
        </p>
      </section>

      <section className="grid grid-cols-2 gap-3 lg:grid-cols-4">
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
              <h2 className="text-title text-foreground-50">문서 현황</h2>
              <span className="text-caption text-foreground-500">팀별 읽음은 마지막 변경 알림 기준</span>
            </div>
            <div className="overflow-x-auto">
              <table className="w-full min-w-[720px] text-left">
                <thead>
                  <tr className="border-b border-background-700/60 text-caption text-foreground-500">
                    <th className="px-5 py-2.5 font-normal">문서</th>
                    <th className="px-3 py-2.5 font-normal">상태</th>
                    <th className="whitespace-nowrap px-3 py-2.5 font-normal">승인 설정</th>
                    <th className="px-5 py-2.5 font-normal">팀별 읽음</th>
                  </tr>
                </thead>
                <tbody>
                  {overview.documents.map((doc) => (
                    <tr key={doc.id} className="border-b border-background-800/70 last:border-0">
                      <td className="px-5 py-3 align-top">
                        <Link
                          to={`/documents/${doc.id}`}
                          className="text-body text-foreground-100 transition hover:text-primary-300"
                        >
                          {doc.name}
                        </Link>
                        <p className="text-caption text-foreground-500">
                          {doc.team} · HEAD v{doc.head_version}
                        </p>
                      </td>
                      <td className="px-3 py-3 align-top">
                        {doc.state === 'PENDING_APPROVAL' ? (
                          <span className="flex flex-col items-start gap-0.5">
                            <Badge tone="warning" dot>
                              v{doc.head_version + 1} 승인 대기
                            </Badge>
                            <span className="text-caption text-foreground-500">
                              승인권자 {doc.approver}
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
                        <ReadCounts counts={doc.read_counts} />
                      </td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>
          </section>

          <section className="panel overflow-hidden">
            <div className="border-b border-background-700/60 px-5 py-4">
              <h2 className="text-title text-foreground-50">팀 현황</h2>
            </div>
            <div className="overflow-x-auto">
              <table className="w-full min-w-[480px] text-left">
                <thead>
                  <tr className="border-b border-background-700/60 text-caption text-foreground-500">
                    <th className="px-5 py-2.5 font-normal">팀</th>
                    <th className="px-3 py-2.5 font-normal">문서</th>
                    <th className="px-5 py-2.5 font-normal">미확인</th>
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
                          PL {team.leader_name ?? '미정'} · {team.member_count}명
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
          <div className="flex items-center justify-between">
            <h2 className="text-title text-foreground-50">업데이트 알림</h2>
            <span className="text-caption text-foreground-500">확인 응답 필요 없음</span>
          </div>
          <ul className="mt-3 space-y-3">
            {overview.updates.map((item) => (
              <li key={item.id} className="border-b border-background-800/70 pb-3 last:border-0">
                <div className="flex flex-wrap items-center gap-1.5">
                  <Badge tone={UPDATE_KIND[item.kind].tone}>{UPDATE_KIND[item.kind].label}</Badge>
                  <span className="text-caption text-foreground-500">{item.time}</span>
                </div>
                <Link
                  to={`/documents/${item.doc_id}`}
                  className="mt-1.5 block text-body text-foreground-100 transition hover:text-primary-300"
                >
                  {item.doc} {item.version}
                </Link>
                <p className="mt-0.5 text-small leading-relaxed text-foreground-400">
                  {item.message}
                </p>
              </li>
            ))}
          </ul>
        </aside>
      </div>
    </div>
  )
}

export default OverviewPage
