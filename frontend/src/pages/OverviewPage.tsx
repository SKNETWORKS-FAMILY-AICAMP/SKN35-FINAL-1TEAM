import { useQuery } from '@tanstack/react-query'
import { useState } from 'react'
import { Link, Navigate } from 'react-router'

import { formatDateTime, REVIEW_MOCKED } from '../api/documents'
import {
  governanceQueries,
  type DocumentOverview,
  type TeamOverview,
  type TeamResponseCount,
} from '../api/governance'
import { formatDate, PROJECT_STATUS_LABEL } from '../api/project'
import Badge from '../components/Badge'
import Page from '../components/Page'
import { QueryError, SkeletonRows } from '../components/QueryState'
import { useCurrentUser } from '../hooks/useAuth'

const HOUR_MS = 60 * 60 * 1000
const DAY_MS = 24 * HOUR_MS

// 박스 안 스크롤 높이: 넓은 화면은 화면 높이에 맞추고(헤더·제목·요약 카드·아래 여백을 뺀 만큼), 좁은 화면은 고정 상한
const SCROLL_BOX = 'max-h-[560px] lg:h-[calc(100dvh-476px)] lg:max-h-none lg:min-h-[360px]'

type DocFilter = 'all' | 'pending' | 'waiting'

const FILTER_LABEL: Record<DocFilter, string> = {
  all: '전체',
  pending: '승인 대기',
  waiting: '미응답 있는 문서',
}

// 승인 대기 중이면 대기 버전을, 아니면 HEAD 를 연다 (목업은 문서 id 로 연다)
function overviewDocPath(doc: DocumentOverview): string | null {
  if (REVIEW_MOCKED) return `/documents/${doc.document_id}`
  const versionId = doc.pending_version_id ?? doc.head_version_id
  return versionId ? `/versions/${versionId}` : null
}

function waitingDays(requestedAt: string): number {
  return Math.floor((Date.now() - new Date(requestedAt).getTime()) / DAY_MS)
}

// "방금" / "2시간 전" / "어제 20:15" / "11.24 09:10"
function relativeTime(iso: string): string {
  const at = new Date(iso)
  const diff = Date.now() - at.getTime()
  if (diff < HOUR_MS) return '방금'
  const startOfToday = new Date()
  startOfToday.setHours(0, 0, 0, 0)
  if (at >= startOfToday) return `${Math.floor(diff / HOUR_MS)}시간 전`
  if (at.getTime() >= startOfToday.getTime() - DAY_MS) return `어제 ${formatDateTime(iso).slice(6)}`
  return formatDateTime(iso)
}

// 하루가 안 되면 0일로 내림되어 바로 처리된 것처럼 보이므로 시간으로 보여 준다
function durationLabel(days: number): string {
  if (days >= 1) return `${days}일`
  const hours = Math.round(days * 24)
  return hours < 1 ? '1시간 미만' : `${hours}시간`
}

function startOfWeek(): number {
  const d = new Date()
  d.setHours(0, 0, 0, 0)
  d.setDate(d.getDate() - ((d.getDay() + 6) % 7)) // 월요일 시작
  return d.getTime()
}

// 팀원 1명 이상이 "작업 필요/불필요"로 응답하면 그 팀은 응답한 것으로 본다 (보낸 변경 화면과 같은 기준)
const teamResponded = (c: TeamResponseCount) => c.responded > 0
// 마지막 변경 알림에 아직 응답하지 않은 사람이 있는 문서 (요약 카드의 미응답 알림과 같은 사람 단위)
const hasUnanswered = (doc: DocumentOverview) => doc.read_counts.some((c) => c.responded < c.total)

function TeamResponse({ counts }: { counts: TeamResponseCount[] }) {
  if (counts.length === 0) return <span className="text-small text-foreground-600">알림 전</span>
  const done = counts.filter(teamResponded).length
  return (
    <span
      className="inline-flex items-center gap-2"
      title={counts.map((c) => `${c.team} ${c.responded}/${c.total}명`).join('\n')}
    >
      <span className="whitespace-nowrap text-small text-foreground-200">
        {counts.length}팀 중 {done}팀 응답
      </span>
      <span className="flex items-center gap-0.5" aria-hidden>
        {counts.map((c) => (
          <span
            key={c.team}
            className={`h-3.5 w-1 rounded-full ${teamResponded(c) ? 'bg-accent-400' : 'bg-background-600'}`}
          />
        ))}
      </span>
    </span>
  )
}

const CARD_TONE = {
  primary: {
    icon: 'border-primary-500/30 text-primary-300',
    dot: 'bg-primary-400',
    ring: 'border-primary-500/50',
  },
  amber: {
    icon: 'border-amber-400/30 text-amber-300',
    dot: 'bg-amber-400',
    ring: 'border-amber-400/50',
  },
  red: { icon: 'border-red-400/30 text-red-300', dot: 'bg-red-400', ring: 'border-red-400/50' },
}

interface SummaryCardProps {
  icon: string
  tone: keyof typeof CARD_TONE
  label: string
  sub: string
  value: number
  unit: string
  foot: string
  active: boolean
  onClick: () => void
}

// 요약 카드. 누르면 아래 문서 현황이 그 조건으로 걸러진다
function SummaryCard({
  icon,
  tone,
  label,
  sub,
  value,
  unit,
  foot,
  active,
  onClick,
}: SummaryCardProps) {
  const t = CARD_TONE[tone]
  return (
    <button
      type="button"
      onClick={onClick}
      aria-pressed={active}
      className={`panel-flat flex cursor-pointer flex-col p-5 text-left transition hover:border-background-500 ${active ? t.ring : ''}`}
    >
      <span className="flex items-center gap-3">
        <span
          className={`flex h-10 w-10 shrink-0 items-center justify-center rounded-lg border bg-background-900/60 ${t.icon}`}
        >
          <i className={`${icon} text-lg`} />
        </span>
        <span className="min-w-0">
          <span className="block text-small text-foreground-400">{label}</span>
          <span className="mt-0.5 flex items-center gap-1.5 text-caption text-foreground-300">
            <span className={`h-1.5 w-1.5 shrink-0 rounded-full ${t.dot}`} />
            <span className="truncate">{sub}</span>
          </span>
        </span>
      </span>
      <span className="stat-value mt-5 text-[40px] font-light leading-none text-foreground-50">
        {value}
        <span className="ml-1.5 text-body text-foreground-500">{unit}</span>
      </span>
      <span className="mt-5 flex items-center gap-1.5 border-t border-background-700/60 pt-3 text-caption text-foreground-400">
        <i className="ri-information-line shrink-0" />
        <span className="truncate">{foot}</span>
      </span>
    </button>
  )
}

function TeamRow({ team }: { team: TeamOverview }) {
  const waiting = team.unread_alerts > 0
  const detail = [
    `PL ${team.leader_names.join(', ') || '미정'}`,
    `문서 ${team.document_count}`,
    waiting ? (team.overdue_alerts > 0 ? `2일 경과 ${team.overdue_alerts}건` : null) : '응답 완료',
  ]
    .filter(Boolean)
    .join(' · ')
  return (
    <li
      className={`flex items-center justify-between gap-3 border-b border-l-2 border-b-background-800/70 py-3 pl-[18px] pr-5 last:border-b-0 ${waiting ? 'border-l-red-400/70' : 'border-l-transparent'}`}
    >
      <div className="min-w-0">
        <p className="truncate text-body text-foreground-100">{team.name}</p>
        <p className="truncate text-caption text-foreground-500">{detail}</p>
      </div>
      {waiting ? (
        <span className="flex shrink-0 items-center gap-1.5 rounded-full border border-red-400/30 bg-red-400/10 px-2 py-0.5 text-caption text-red-300">
          <span className="h-1.5 w-1.5 rounded-full bg-red-400" />
          미응답 {team.unread_alerts}
        </span>
      ) : (
        <span className="shrink-0 text-caption text-foreground-600">미응답 없음</span>
      )}
    </li>
  )
}

// PM·PMO 가 보는 프로젝트 전체 현황 (기획서 4-1 "PM과 PMO 팀").
// PM·PMO 는 업데이트 알림을 받지 않는 대신 여기서 문서·승인·응답 현황을 한 번에 본다.
// 배치는 PM 이 보는 순서: 막힌 것(요약 카드) → 늦는 팀(팀 현황) → 문서별 상태(문서 현황)
function OverviewPage() {
  const { project, can } = useCurrentUser()
  const [filter, setFilter] = useState<DocFilter>('all')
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

  const pageMeta = (
    <>
      <span className="mr-2 inline-flex items-center gap-1 rounded-full border border-accent-500/30 px-2 py-0.5 align-middle text-caption tracking-wide text-accent-300">
        <i className="ri-shield-check-line" /> PM 전용
      </span>
      HEAD 문서, 승인 대기, 팀별 응답을 한 화면에서 봅니다. 카드를 누르면 아래 목록이 걸러집니다.
    </>
  )

  if (isPending) {
    return (
      <Page title="전체 현황" meta={pageMeta}>
        <SkeletonRows rows={6} className="panel p-5" />
      </Page>
    )
  }
  if (isError) {
    return (
      <Page title="전체 현황" meta={pageMeta}>
        <QueryError message="전체 현황을 불러오지 못했습니다." onRetry={() => refetch()} />
      </Page>
    )
  }

  const { stats, documents } = overview
  const weekStart = startOfWeek()
  const approvedThisWeek = documents.filter(
    (d) => d.approved_at && new Date(d.approved_at).getTime() >= weekStart,
  ).length
  const longestWait = Math.max(
    -1,
    ...documents.flatMap((d) => (d.requested_at ? [waitingDays(d.requested_at)] : [])),
  )
  // 미응답이 많은 팀을 위로. 같으면 원래 순서
  const teams = [...overview.teams].sort((a, b) => b.unread_alerts - a.unread_alerts)
  const waitingTeams = teams.filter((t) => t.unread_alerts > 0)
  const overdueTeams = teams.filter((t) => t.overdue_alerts > 0)
  const pendingCount = documents.filter((d) => d.state === 'PENDING_APPROVAL').length

  const visibleDocs = documents.filter((d) =>
    filter === 'pending'
      ? d.state === 'PENDING_APPROVAL'
      : filter === 'waiting'
        ? hasUnanswered(d)
        : true,
  )
  const toggle = (next: DocFilter) => setFilter((cur) => (cur === next ? 'all' : next))

  const projectFacts = [
    { icon: 'ri-flag-line', label: '상태', value: PROJECT_STATUS_LABEL[project.status] },
    { icon: 'ri-calendar-line', label: '시작', value: formatDate(project.created_at) },
    { icon: 'ri-team-line', label: '참여 인원', value: `${stats.member_count}명` },
  ]

  return (
    <Page
      title="전체 현황"
      meta={pageMeta}
      actions={
        <dl className="flex divide-x divide-background-700/60">
          {projectFacts.map((f) => (
            <div key={f.label} className="px-4 first:pl-0 last:pr-0">
              <dt className="flex items-center gap-1 text-caption text-foreground-500">
                <i className={f.icon} /> {f.label}
              </dt>
              <dd className="mt-0.5 text-lead text-foreground-100">{f.value}</dd>
            </div>
          ))}
        </dl>
      }
    >
      <section className="grid grid-cols-1 gap-3 md:grid-cols-3">
        <SummaryCard
          icon="ri-file-shield-2-line"
          tone="primary"
          label="승인된 HEAD 문서"
          sub={`전체 ${documents.length}개 문서 중 확정`}
          value={stats.head_documents}
          unit="건"
          foot={`이번 주 ${approvedThisWeek}건 반영`}
          active={filter === 'all'}
          onClick={() => setFilter('all')}
        />
        <SummaryCard
          icon="ri-time-line"
          tone="amber"
          label="승인 대기"
          sub={`오늘 처리 ${stats.decided_today}건`}
          value={stats.pending_approvals}
          unit="건"
          foot={[
            longestWait < 0
              ? '대기 중인 건 없음'
              : longestWait < 1
                ? '모두 오늘 요청'
                : `최장 ${longestWait}일`,
            stats.avg_approval_days === null
              ? null
              : `평균 처리 ${durationLabel(stats.avg_approval_days)}`,
          ]
            .filter(Boolean)
            .join(' · ')}
          active={filter === 'pending'}
          onClick={() => toggle('pending')}
        />
        <SummaryCard
          icon="ri-notification-3-line"
          tone="red"
          label="응답 대기 팀"
          sub={`미응답 알림 ${stats.unread_alerts}건`}
          value={waitingTeams.length}
          unit="팀"
          foot={
            stats.overdue_alerts > 0
              ? `2일 경과 ${stats.overdue_alerts}건 · 리마인드 발송됨`
              : '2일 넘은 미응답 없음'
          }
          active={filter === 'waiting'}
          onClick={() => toggle('waiting')}
        />
      </section>

      <div className="grid grid-cols-1 gap-5 lg:grid-cols-[minmax(0,1fr)_300px]">
        <section className={`panel flex flex-col overflow-hidden lg:order-2 ${SCROLL_BOX}`}>
          <div className="flex shrink-0 items-center justify-between border-b border-background-700/60 px-5 py-4">
            <h2 className="text-subtitle font-semibold text-foreground-50">
              팀 현황
              <span className="ml-2 text-small font-normal text-foreground-500">
                {teams.length}팀
              </span>
            </h2>
            <span className="flex items-center gap-1 text-caption text-foreground-500">
              <i className="ri-sort-desc" /> 미응답 많은 순
            </span>
          </div>
          <ul className="min-h-0 flex-1 overflow-y-auto">
            {teams.length === 0 && (
              <li className="px-5 py-10 text-center text-body text-foreground-500">
                아직 만든 팀이 없습니다.
              </li>
            )}
            {teams.map((team) => (
              <TeamRow key={team.project_team_id} team={team} />
            ))}
          </ul>
          <div className="shrink-0 space-y-1.5 border-t border-background-700/60 px-5 py-3">
            <p className="text-small text-foreground-300">
              미응답 알림 <span className="text-foreground-50">{stats.unread_alerts}건</span> ·{' '}
              {waitingTeams.length}팀 대기
            </p>
            {overdueTeams.length > 0 && (
              <p className="flex items-center gap-1.5 text-caption text-amber-300">
                <i className="ri-error-warning-line shrink-0" />
                <span className="truncate">
                  {overdueTeams[0].name}
                  {overdueTeams.length > 1 && ` 외 ${overdueTeams.length - 1}팀`} 2일 경과 ·
                  리마인드 발송됨
                </span>
              </p>
            )}
          </div>
        </section>

        <section className={`panel flex flex-col overflow-hidden lg:order-1 ${SCROLL_BOX}`}>
          <div className="flex shrink-0 items-center justify-between gap-3 border-b border-background-700/60 px-5 py-4">
            <h2 className="text-subtitle font-semibold text-foreground-50">
              문서 현황
              <span className="ml-2 text-small font-normal text-foreground-500">
                {visibleDocs.length}건
              </span>
              {filter !== 'all' && (
                <button
                  type="button"
                  onClick={() => setFilter('all')}
                  className="ml-2 inline-flex cursor-pointer items-center gap-1 rounded-full border border-background-600/70 px-2 py-0.5 align-middle text-caption font-normal text-foreground-300 transition hover:text-foreground-50"
                >
                  {FILTER_LABEL[filter]} <i className="ri-close-line" />
                </button>
              )}
            </h2>
            <span className="hidden items-center gap-1 text-caption text-foreground-500 sm:flex">
              <i className="ri-send-plane-line" /> 팀 응답은 마지막 변경 알림 기준
            </span>
          </div>
          <div className="min-h-0 flex-1 overflow-auto">
            <table className="w-full min-w-[680px] text-left">
              <thead className="sticky top-0 z-10 bg-background-900">
                <tr className="text-caption text-foreground-500 shadow-[inset_0_-1px_0] shadow-background-700/60">
                  <th className="px-5 py-2.5 font-normal">문서</th>
                  <th className="px-3 py-2.5 font-normal">상태</th>
                  <th className="px-3 py-2.5 font-normal">승인 정보</th>
                  <th className="px-5 py-2.5 text-right font-normal">팀 응답</th>
                </tr>
              </thead>
              <tbody>
                {visibleDocs.length === 0 && (
                  <tr>
                    <td
                      colSpan={4}
                      className="px-5 py-10 text-center text-body text-foreground-500"
                    >
                      {filter === 'all'
                        ? '아직 올라온 문서가 없습니다.'
                        : `${FILTER_LABEL[filter]} 문서가 없습니다.`}
                    </td>
                  </tr>
                )}
                {visibleDocs.map((doc) => {
                  const path = overviewDocPath(doc)
                  const pending = doc.state === 'PENDING_APPROVAL'
                  return (
                    <tr
                      key={doc.document_id}
                      className="border-b border-background-800/70 last:border-0"
                    >
                      <td className="px-5 py-3.5">
                        <div className="flex items-center gap-3">
                          <span
                            className={`flex h-9 w-9 shrink-0 items-center justify-center rounded-lg border ${pending ? 'border-amber-400/30 text-amber-300' : 'border-accent-500/30 text-accent-300'}`}
                          >
                            <i className={pending ? 'ri-time-line' : 'ri-lock-line'} />
                          </span>
                          <div className="min-w-0">
                            {path ? (
                              <Link
                                to={path}
                                className="block truncate text-body text-foreground-100 transition hover:text-primary-300"
                              >
                                {doc.name}
                              </Link>
                            ) : (
                              <span className="block truncate text-body text-foreground-100">
                                {doc.name}
                              </span>
                            )}
                            <p className="truncate text-caption text-foreground-500">
                              {doc.team}
                              {doc.submitter && ` · ${doc.submitter}`}
                              {doc.approval_policy === 'SKIP' && ' · 승인 생략 문서'}
                            </p>
                          </div>
                        </div>
                      </td>
                      <td className="px-3 py-3.5">
                        {pending ? (
                          <Badge tone="warning" dot>
                            v{(doc.head_version ?? 0) + 1} 승인 대기
                          </Badge>
                        ) : (
                          <Badge tone="accent" dot>
                            v{doc.head_version} HEAD 반영
                          </Badge>
                        )}
                      </td>
                      <td className="px-3 py-3.5">
                        {pending ? (
                          <>
                            <p className="whitespace-nowrap text-small text-foreground-200">
                              {doc.requested_at && `${relativeTime(doc.requested_at)} 제출 · `}
                              검토 중
                            </p>
                            <p className="whitespace-nowrap text-caption text-foreground-500">
                              승인권자 {doc.approver} · 승인 후 HEAD 반영
                            </p>
                          </>
                        ) : (
                          <>
                            <p className="whitespace-nowrap text-small text-foreground-200">
                              {doc.approved_at
                                ? `${formatDateTime(doc.approved_at)} 승인`
                                : `${formatDateTime(doc.updated_at)} 반영`}
                            </p>
                            <p className="text-caption text-foreground-500">HEAD 버전</p>
                          </>
                        )}
                      </td>
                      <td className="px-5 py-3.5 text-right">
                        <TeamResponse counts={doc.read_counts} />
                      </td>
                    </tr>
                  )
                })}
              </tbody>
            </table>
          </div>
          <div className="flex shrink-0 items-center justify-between gap-3 border-t border-background-700/60 px-5 py-3 text-caption text-foreground-400">
            <span className="flex items-center gap-3">
              <span className="flex items-center gap-1.5">
                <span className="h-1.5 w-1.5 rounded-full bg-accent-400" />
                HEAD 반영 {documents.length - pendingCount}
              </span>
              <span className="flex items-center gap-1.5">
                <span className="h-1.5 w-1.5 rounded-full bg-amber-400" />
                승인 대기 {pendingCount}
              </span>
            </span>
            <Link
              to="/documents"
              className="flex items-center gap-0.5 text-small text-foreground-300 transition hover:text-primary-300"
            >
              HEAD 문서 전체 보기 <i className="ri-arrow-right-s-line" />
            </Link>
          </div>
        </section>
      </div>
    </Page>
  )
}

export default OverviewPage
