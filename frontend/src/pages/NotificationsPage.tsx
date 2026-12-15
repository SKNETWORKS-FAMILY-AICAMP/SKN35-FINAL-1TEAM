import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query'
import { useState } from 'react'
import { Link } from 'react-router'

import type { TeamResponse } from '../api/documents'
import {
  formatUnreadCount,
  NOTIFICATION_KIND_LABEL,
  notificationQueries,
  respondToNotification,
  type NotificationKind,
  type ReceivedNotification,
  type SentChange,
  type TeamCheck,
} from '../api/notifications'
import Badge, { type BadgeTone } from '../components/Badge'
import ChangeRequestDialog from '../components/ChangeRequestDialog'
import { QueryError, SkeletonCards } from '../components/QueryState'
import Toast from '../components/Toast'
import { useCurrentUser } from '../hooks/useAuth'
import { useMarkNotificationRead } from '../hooks/useNotificationRead'
import { useToast } from '../hooks/useToast'

type Tab = 'received' | 'sent'

// 변경·새 문서 알림만 확인 응답(작업 필요 / 작업 불필요)을 받는다 (기획서 5-2)
const NEEDS_RESPONSE: NotificationKind[] = ['CHANGE', 'NEW_DOCUMENT']

const KIND_TONE: Record<NotificationKind, BadgeTone> = {
  CHANGE: 'primary',
  NEW_DOCUMENT: 'primary',
  APPROVAL_REQUEST: 'warning',
  APPROVAL_RESULT: 'accent',
  CHANGE_REQUEST: 'warning',
}

interface Stat {
  label: string
  value: number
  tone: string
  hint: string
}

// 미확인 수는 목록(최근 100건)이 아니라 unread 조회로 센다
function receivedStats(items: ReceivedNotification[], unreadCount: number): Stat[] {
  return [
    {
      label: '미확인',
      value: unreadCount,
      tone: 'text-red-300',
      hint: '빨간 점으로 표시',
    },
    {
      label: '2일 경과',
      value: items.filter((n) => n.overdue).length,
      tone: 'text-amber-300',
      hint: '자동 리마인드 대상',
    },
    {
      label: '확인 완료',
      value: items.filter((n) => !n.unread).length,
      tone: 'text-accent-400',
      hint: '누가 눌렀는지 기록',
    },
  ]
}

// 영향 팀 칩 모양. none = 알림 받을 팀원이 없어 응답할 수 없는 팀
const TEAM_CHIP: Record<TeamCheck['state'], { className: string; icon: string; label: string }> = {
  done: {
    className: 'border-accent-500/30 bg-accent-500/10 text-accent-300',
    icon: 'ri-check-line',
    label: '확인완료',
  },
  pending: {
    className: 'border-amber-400/30 bg-amber-400/10 text-amber-300',
    icon: 'ri-time-line',
    label: '미확인',
  },
  none: {
    className: 'border-background-600/70 bg-background-800/60 text-foreground-500',
    icon: 'ri-user-unfollow-line',
    label: '수신자 없음',
  },
}

const SENT_TONE: Record<SentChange['status'], BadgeTone> = {
  '확인 완료': 'accent',
  '확인 진행': 'warning',
  '수신자 없음': 'warning',
}

function sentStats(items: SentChange[]): Stat[] {
  // 수신자 없는 팀은 응답할 수 없으니 확인/미확인 어느 쪽에도 세지 않는다
  const teams = items.flatMap((c) => c.targetTeams).filter((t) => t.state !== 'none')
  const done = teams.filter((t) => t.state === 'done').length
  return [
    { label: '확인 완료 팀', value: done, tone: 'text-accent-400', hint: '영향 팀 응답 기준' },
    {
      label: '미확인 팀',
      value: teams.length - done,
      tone: 'text-amber-300',
      hint: '아직 응답 없음',
    },
    {
      label: '확인 완료한 변경',
      value: items.filter((c) => c.status === '확인 완료').length,
      tone: 'text-primary-300',
      hint: '모든 팀 확인',
    },
  ]
}

function SummaryLines({ lines }: { lines: string[] }) {
  return (
    <ol className="mt-3 space-y-1.5 border-l border-background-700/80 pl-3.5">
      {lines.map((line) => (
        <li key={line} className="text-body leading-relaxed text-foreground-300">
          {line}
        </li>
      ))}
    </ol>
  )
}

function EmptyState({
  icon,
  iconColor,
  message,
}: {
  icon: string
  iconColor: string
  message: string
}) {
  return (
    <div className="panel flex flex-col items-center gap-2 py-16 text-center">
      <span
        className={`flex h-10 w-10 items-center justify-center rounded-full border border-background-600/70 ${iconColor}`}
      >
        <i className={`${icon} text-lg`} />
      </span>
      <p className="text-lead text-foreground-200">{message}</p>
    </div>
  )
}

function NotificationsPage() {
  const queryClient = useQueryClient()
  const toast = useToast()
  const { can } = useCurrentUser()
  const [tab, setTab] = useState<Tab>('received')
  const [requestTarget, setRequestTarget] = useState<ReceivedNotification | null>(null)

  const receivedQuery = useQuery(notificationQueries.received())
  const received = receivedQuery.data ?? []
  const { data: unread = [] } = useQuery(notificationQueries.unread())
  const sentQuery = useQuery(notificationQueries.sent())
  const sent = sentQuery.data ?? []

  const respond = useMutation({
    mutationFn: ({ id, response }: { id: string; response: TeamResponse }) =>
      respondToNotification(id, response),
    onSuccess: (_, { response }) => {
      // 종 아이콘·사이드바·대시보드가 같은 ['notifications', ...] 키를 쓴다
      queryClient.invalidateQueries({ queryKey: ['notifications'] })
      toast.show(`'${response}'로 응답했습니다. 제출자 화면의 읽음 카운트에 반영됩니다.`)
    },
  })

  // 승인 결과 알림은 확인을 누르거나 버전 화면을 열면(useReadResultsOnVisit) 읽음이 된다
  const markRead = useMarkNotificationRead()

  const unreadCount = unread.length
  const stats = tab === 'received' ? receivedStats(received, unreadCount) : sentStats(sent)
  const tabs: { key: Tab; label: string }[] = [
    { key: 'received', label: `받은 알림 ${formatUnreadCount(unreadCount)}` },
    { key: 'sent', label: `보낸 변경 ${sent.length}` },
  ]

  return (
    <div className="space-y-5 pb-16">
      <section className="flex flex-col gap-4 lg:flex-row lg:items-end lg:justify-between">
        <div>
          <p className="overline">SHOP · 쇼핑몰 구축 · 알림</p>
          <h1 className="mt-3 text-[28px] leading-tight text-foreground-50 md:text-[34px]">
            <span className="font-semibold">변경</span>{' '}
            <span className="font-light text-foreground-200">알림</span>
          </h1>
          <p className="mt-2 max-w-2xl text-lead leading-relaxed text-foreground-400">
            확정된 변경만 발송됩니다. 내가 받은 변경과 내가 보낸 변경의 확인 상태를 탭으로 나눠
            봅니다.
          </p>
        </div>
        <div className="flex h-9 w-fit items-center rounded-md border border-background-600/70 bg-background-900/60 p-1">
          {tabs.map((item) => (
            <button
              key={item.key}
              type="button"
              onClick={() => setTab(item.key)}
              className={`h-7 cursor-pointer whitespace-nowrap rounded-full px-3.5 text-small transition ${tab === item.key ? 'bg-foreground-50 text-background-950' : 'text-foreground-400 hover:text-foreground-100'}`}
            >
              {item.label}
            </button>
          ))}
        </div>
      </section>

      <section className="grid grid-cols-1 gap-3 sm:grid-cols-3">
        {stats.map((stat) => (
          <div key={stat.label} className="panel-flat px-4 py-3.5">
            <p className="text-small text-foreground-400">{stat.label}</p>
            <p className={`stat-value mt-2 text-[24px] leading-none ${stat.tone}`}>{stat.value}</p>
            <p className="mt-1.5 text-caption text-foreground-600">{stat.hint}</p>
          </div>
        ))}
      </section>

      {tab === 'received' && receivedQuery.isLoading && (
        <SkeletonCards count={3} className="space-y-3" />
      )}
      {tab === 'received' && receivedQuery.isError && (
        <QueryError
          message="받은 알림을 불러오지 못했습니다."
          onRetry={() => receivedQuery.refetch()}
        />
      )}
      {tab === 'received' && receivedQuery.isSuccess && (
        <section className="space-y-3">
          {received.map((n) => (
            <article
              key={n.id}
              className={`panel p-4 transition md:p-5 ${n.unread ? 'border-background-600/90' : 'opacity-90 hover:opacity-100'}`}
            >
              <div className="flex flex-wrap items-start justify-between gap-2">
                <div className="flex min-w-0 items-start gap-2.5">
                  <span
                    className={`mt-1.5 h-2 w-2 shrink-0 rounded-full ${n.unread ? 'animate-pulse-dot bg-red-400' : 'bg-background-600'}`}
                  />
                  <div className="min-w-0">
                    <div className="flex flex-wrap items-center gap-2">
                      <Badge tone={KIND_TONE[n.kind]}>{NOTIFICATION_KIND_LABEL[n.kind]}</Badge>
                      <Link
                        to={n.href}
                        className="cursor-pointer text-subtitle font-medium text-foreground-50 transition hover:text-primary-300"
                      >
                        {n.title}
                      </Link>
                      {n.overdue && (
                        <Badge tone="warning" icon="ri-alarm-warning-line">
                          {n.reminded ? '2일 경과 · 리마인드' : '2일 경과'}
                        </Badge>
                      )}
                    </div>
                    <p className="mt-1 text-caption text-foreground-500">{n.time}</p>
                  </div>
                </div>
              </div>

              <SummaryLines lines={n.summary} />

              <div className="mt-3.5 flex flex-wrap items-center gap-2 border-t border-background-700/60 pt-3">
                <Link
                  to={n.href}
                  className="flex cursor-pointer items-center gap-1 whitespace-nowrap rounded-md border border-background-600/80 px-2.5 py-1.5 text-small text-foreground-200 transition hover:border-primary-500/40 hover:text-primary-200"
                >
                  <i className="ri-contrast-drop-2-line text-lead" /> 변경 보기
                </Link>
                {/* 변경 요청 대화상자는 문서 ID 가 필요하다. 백엔드 알림에 document_id 가 오면 열린다 */}
                {NEEDS_RESPONSE.includes(n.kind) && n.docId && (
                  <button
                    type="button"
                    onClick={() => setRequestTarget(n)}
                    className="cursor-pointer whitespace-nowrap px-1 text-small text-foreground-400 underline-offset-2 transition hover:text-primary-200 hover:underline"
                  >
                    변경 요청
                  </button>
                )}
                {n.kind === 'APPROVAL_REQUEST' && !n.unread ? (
                  // 승인·반려·취소·승인권자 변경으로 처리된 요청은 백엔드가 읽음으로 닫는다
                  <p className="ml-auto flex items-center gap-1 text-caption text-foreground-500">
                    <i className="ri-check-double-line" /> 처리된 요청
                  </p>
                ) : n.kind === 'APPROVAL_REQUEST' ? (
                  <Link
                    to={n.href}
                    className="ml-auto h-7 cursor-pointer whitespace-nowrap rounded-md bg-foreground-50 px-3 py-1 text-small font-medium text-background-950 transition hover:bg-foreground-100"
                  >
                    승인하러 가기
                  </Link>
                ) : n.kind === 'APPROVAL_RESULT' && n.unread ? (
                  <button
                    type="button"
                    disabled={markRead.isPending}
                    onClick={() => markRead.mutate(n.id)}
                    className="ml-auto h-7 cursor-pointer whitespace-nowrap rounded-md border border-background-600/80 px-3 text-small text-foreground-200 transition hover:border-background-500 hover:text-foreground-50 disabled:cursor-wait disabled:opacity-60"
                  >
                    확인
                  </button>
                ) : !NEEDS_RESPONSE.includes(n.kind) ? (
                  <p className="ml-auto flex items-center gap-1 text-caption text-foreground-500">
                    <i className="ri-check-double-line" /> 확인함
                  </p>
                ) : n.unread && can.respond ? (
                  <div className="ml-auto flex items-center gap-1.5">
                    <button
                      type="button"
                      onClick={() => respond.mutate({ id: n.id, response: '작업 필요' })}
                      className="h-7 cursor-pointer whitespace-nowrap rounded-md bg-foreground-50 px-3 text-small font-medium text-background-950 transition hover:bg-foreground-100"
                    >
                      작업 필요
                    </button>
                    <button
                      type="button"
                      onClick={() => respond.mutate({ id: n.id, response: '작업 불필요' })}
                      className="h-7 cursor-pointer whitespace-nowrap rounded-md border border-background-600/80 px-3 text-small text-foreground-200 transition hover:border-background-500 hover:text-foreground-50"
                    >
                      작업 불필요
                    </button>
                  </div>
                ) : (
                  <p className="ml-auto flex items-center gap-1 text-caption text-accent-400">
                    <i className="ri-check-double-line" /> {n.response ?? '응답'} 완료
                  </p>
                )}
              </div>
            </article>
          ))}
          {received.length === 0 && (
            <EmptyState
              icon="ri-check-double-line"
              iconColor="text-accent-400"
              message="받은 변경 알림이 없습니다."
            />
          )}
        </section>
      )}

      {tab === 'sent' && sentQuery.isLoading && <SkeletonCards count={3} className="space-y-3" />}
      {tab === 'sent' && sentQuery.isError && (
        <QueryError message="보낸 변경을 불러오지 못했습니다." onRetry={() => sentQuery.refetch()} />
      )}
      {tab === 'sent' && sentQuery.isSuccess && (
        <section className="space-y-3">
          {sent.map((change) => {
            const answerable = change.targetTeams.filter((t) => t.state !== 'none')
            const doneCount = answerable.filter((t) => t.state === 'done').length
            return (
              <article key={change.id} className="panel p-4 md:p-5">
                <div className="flex flex-wrap items-start justify-between gap-2">
                  <div className="min-w-0">
                    <div className="flex flex-wrap items-center gap-2">
                      <Link
                        to={`/versions/${change.versionId}`}
                        className="cursor-pointer text-subtitle font-medium text-foreground-50 transition hover:text-primary-300"
                      >
                        {change.doc}
                      </Link>
                      <span className="rounded-sm border border-primary-500/30 bg-primary-500/10 px-1.5 py-0.5 text-caption text-primary-300">
                        검토 {change.version}
                      </span>
                      <Badge tone={SENT_TONE[change.status]}>
                        {change.status}
                      </Badge>
                    </div>
                    <p className="mt-1 flex items-center gap-1.5 text-caption text-foreground-500">
                      <i className="ri-upload-cloud-2-line text-small" /> 내가 제출 · {change.time}
                    </p>
                  </div>
                  <span className="shrink-0 text-small text-foreground-400">
                    확인 {doneCount} / {answerable.length}
                  </span>
                </div>

                <SummaryLines lines={change.summary} />

                <div className="mt-3.5 flex flex-wrap items-center gap-1.5 border-t border-background-700/60 pt-3">
                  <span className="mr-1 text-caption uppercase tracking-[0.14em] text-foreground-600">
                    영향 팀
                  </span>
                  {change.targetTeams.map((team) => (
                    <span key={team.name} className="inline-flex flex-col gap-0.5">
                      <span
                        className={`inline-flex items-center gap-1 rounded-full border px-2 py-0.5 text-caption ${TEAM_CHIP[team.state].className}`}
                      >
                        <i className={`${TEAM_CHIP[team.state].icon} text-small`} />
                        {team.name} {TEAM_CHIP[team.state].label}
                      </span>
                      {team.note && team.state !== 'none' && (
                        <span
                          className={`pl-1 text-caption leading-tight ${team.state === 'done' ? 'text-foreground-500' : 'text-amber-400'}`}
                          title={team.by ? `응답: ${team.by}` : undefined}
                        >
                          {team.note}
                        </span>
                      )}
                    </span>
                  ))}
                  <Link
                    to={`/versions/${change.versionId}`}
                    className="ml-auto flex cursor-pointer items-center gap-1 whitespace-nowrap rounded-md border border-background-600/80 px-2.5 py-1.5 text-small text-foreground-200 transition hover:border-primary-500/40 hover:text-primary-200"
                  >
                    변경 보기 <i className="ri-arrow-right-s-line text-small" />
                  </Link>
                </div>
              </article>
            )
          })}
          {sent.length === 0 && (
            <EmptyState
              icon="ri-upload-cloud-2-line"
              iconColor="text-foreground-500"
              message="보낸 변경이 없습니다."
            />
          )}
        </section>
      )}

      {requestTarget && (
        <ChangeRequestDialog
          docId={requestTarget.docId ?? ''}
          docName={requestTarget.title}
          paragraphs={[]}
          onClose={() => setRequestTarget(null)}
          onSent={() => {
            setRequestTarget(null)
            toast.show('변경 요청을 보냈습니다. 문서 제출자와 그 팀 PL에게 알림이 갑니다.')
          }}
        />
      )}

      <Toast message={toast.message} textSize="text-small" />
    </div>
  )
}

export default NotificationsPage
