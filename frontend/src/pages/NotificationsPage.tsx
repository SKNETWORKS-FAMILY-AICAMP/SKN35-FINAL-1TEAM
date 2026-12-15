import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query'
import { useState } from 'react'
import { Link, useSearchParams } from 'react-router'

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
import Drawer from '../components/Drawer'
import Page from '../components/Page'
import { QueryError, SkeletonRows } from '../components/QueryState'
import SegmentedTabs, { type SegmentedTabItem } from '../components/SegmentedTabs'
import Toast from '../components/Toast'
import { useCurrentUser } from '../hooks/useAuth'
import { useMarkNotificationRead } from '../hooks/useNotificationRead'
import { useToast } from '../hooks/useToast'

// 받은 알림 = 처리해야 할 일(처리함), 보낸 변경 = 내가 보낸 변경의 확인 추적.
// 성격이 달라 화면 구성도 다르게 둔다: 받은 알림은 줄마다 바로 처리하는 목록, 보낸 변경은 진행 추적표 + 상세 사이드 패널
type Tab = 'received' | 'sent'
type ReceivedFilter = 'todo' | 'overdue' | 'done' | 'all'
type SentFilter = 'progress' | 'done' | 'all'

// 변경·새 문서 알림만 확인 응답(작업 필요 / 작업 불필요)을 받는다 (기획서 5-2)
const NEEDS_RESPONSE: NotificationKind[] = ['CHANGE', 'NEW_DOCUMENT']

const KIND_ICON: Record<NotificationKind, { icon: string; className: string }> = {
  APPROVAL_REQUEST: {
    icon: 'ri-shield-check-line',
    className: 'bg-primary-500/10 text-primary-200',
  },
  APPROVAL_RESULT: {
    icon: 'ri-checkbox-circle-line',
    className: 'bg-accent-500/10 text-accent-300',
  },
  CHANGE: { icon: 'ri-git-commit-line', className: 'bg-background-800 text-foreground-300' },
  NEW_DOCUMENT: { icon: 'ri-file-add-line', className: 'bg-background-800 text-foreground-300' },
  CHANGE_REQUEST: {
    icon: 'ri-chat-forward-line',
    className: 'bg-amber-400/10 text-amber-300',
  },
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
    <div className="flex flex-col items-center gap-2 py-16 text-center">
      <span
        className={`flex h-10 w-10 items-center justify-center rounded-full border border-background-600/70 ${iconColor}`}
      >
        <i className={`${icon} text-lg`} />
      </span>
      <p className="text-lead text-foreground-200">{message}</p>
    </div>
  )
}

// 보낸 변경 한 건의 팀별 확인 현황. 목록에서 줄을 누르면 오른쪽에서 열린다
function SentDetailDrawer({ change, onClose }: { change: SentChange; onClose: () => void }) {
  const answerable = change.targetTeams.filter((t) => t.state !== 'none')
  const doneCount = answerable.filter((t) => t.state === 'done').length
  return (
    <Drawer
      title={change.doc}
      onClose={onClose}
      headerExtra={<Badge tone={SENT_TONE[change.status]}>{change.status}</Badge>}
      footer={
        <Link
          to={`/versions/${change.versionId}`}
          onClick={onClose}
          className="flex h-10 cursor-pointer items-center justify-center gap-1 rounded-md bg-foreground-50 text-body font-medium text-background-950 transition hover:bg-foreground-100"
        >
          변경 내용 보기 <i className="ri-arrow-right-s-line" />
        </Link>
      }
    >
      <div className="space-y-6 px-5 py-5">
        <div className="flex items-center gap-2 text-small text-foreground-500">
          <span className="text-primary-300">{change.version}</span>
          <span>· {change.time} 승인</span>
        </div>

        {change.summary.length > 0 && (
          <section>
            <h3 className="text-small font-medium text-foreground-400">변경 요약</h3>
            <SummaryLines lines={change.summary} />
          </section>
        )}

        <section>
          <div className="flex items-center justify-between">
            <h3 className="text-small font-medium text-foreground-400">영향 팀 확인</h3>
            <span className="text-small tabular-nums text-foreground-300">
              {doneCount} / {answerable.length}
            </span>
          </div>
          <ul className="mt-2 divide-y divide-background-700/60">
            {change.targetTeams.map((team) => (
              <li key={team.name} className="flex items-start justify-between gap-3 py-3">
                <span className="min-w-0">
                  <span className="block text-body text-foreground-100">{team.name}</span>
                  {(team.by || team.note) && team.state !== 'none' && (
                    <span className="mt-0.5 block text-small text-foreground-500">
                      {[team.by, team.note].filter(Boolean).join(' · ')}
                    </span>
                  )}
                </span>
                <span
                  className={`inline-flex shrink-0 items-center gap-1 rounded-full border px-2 py-0.5 text-caption ${TEAM_CHIP[team.state].className}`}
                >
                  <i className={`${TEAM_CHIP[team.state].icon} text-small`} />
                  {TEAM_CHIP[team.state].label}
                </span>
              </li>
            ))}
          </ul>
        </section>
      </div>
    </Drawer>
  )
}

function NotificationsPage() {
  const queryClient = useQueryClient()
  const toast = useToast()
  const { can } = useCurrentUser()
  // 대시보드 "내가 보낸 변경 → 전체 보기"가 ?tab=sent 로 바로 연다
  const [params, setParams] = useSearchParams()
  const tab: Tab = params.get('tab') === 'sent' ? 'sent' : 'received'
  const setTab = (next: Tab) => setParams(next === 'sent' ? { tab: 'sent' } : {}, { replace: true })
  const [receivedFilter, setReceivedFilter] = useState<ReceivedFilter>('todo')
  const [sentFilter, setSentFilter] = useState<SentFilter>('progress')
  const [requestTarget, setRequestTarget] = useState<ReceivedNotification | null>(null)
  const [openChange, setOpenChange] = useState<SentChange | null>(null)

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
      toast.show(`'${response}'로 응답했습니다.`)
    },
  })

  // 승인 결과 알림은 확인을 누르거나 버전 화면을 열면(useReadResultsOnVisit) 읽음이 된다
  const markRead = useMarkNotificationRead()

  const tabs: SegmentedTabItem<Tab>[] = [
    { id: 'received', label: '받은 알림', count: formatUnreadCount(unread.length) },
    { id: 'sent', label: '보낸 변경', count: sent.length },
  ]

  // 받은 알림: 처리할 것부터 본다. 미확인 수는 목록(최근 100건)이 아니라 unread 조회로 센다
  const receivedFilters: SegmentedTabItem<ReceivedFilter>[] = [
    { id: 'todo', label: '처리 필요', count: formatUnreadCount(unread.length) },
    { id: 'overdue', label: '2일 경과', count: received.filter((n) => n.overdue).length },
    { id: 'done', label: '처리 완료', count: received.filter((n) => !n.unread).length },
    { id: 'all', label: '전체', count: received.length },
  ]
  const receivedItems = received.filter((n) =>
    receivedFilter === 'todo'
      ? n.unread
      : receivedFilter === 'overdue'
        ? n.overdue
        : receivedFilter === 'done'
          ? !n.unread
          : true,
  )

  const sentFilters: SegmentedTabItem<SentFilter>[] = [
    {
      id: 'progress',
      label: '확인 진행',
      count: sent.filter((c) => c.status !== '확인 완료').length,
    },
    { id: 'done', label: '확인 완료', count: sent.filter((c) => c.status === '확인 완료').length },
    { id: 'all', label: '전체', count: sent.length },
  ]
  const sentItems = sent.filter((c) =>
    sentFilter === 'progress'
      ? c.status !== '확인 완료'
      : sentFilter === 'done'
        ? c.status === '확인 완료'
        : true,
  )

  // 줄 오른쪽 처리 버튼. 알림 종류·상태마다 할 수 있는 일이 하나로 정해진다
  const renderAction = (n: ReceivedNotification) => {
    if (n.kind === 'APPROVAL_REQUEST') {
      // 승인·반려·취소·승인권자 변경으로 처리된 요청은 백엔드가 읽음으로 닫는다
      return n.unread ? (
        <Link
          to={n.href}
          className="flex h-8 cursor-pointer items-center whitespace-nowrap rounded-md bg-foreground-50 px-3 text-small font-medium text-background-950 transition hover:bg-foreground-100"
        >
          승인하러 가기
        </Link>
      ) : (
        <DoneLabel text="처리됨" />
      )
    }
    if (n.kind === 'APPROVAL_RESULT') {
      return n.unread ? (
        <button
          type="button"
          disabled={markRead.isPending}
          onClick={() => markRead.mutate(n.id)}
          className="h-8 cursor-pointer whitespace-nowrap rounded-md border border-background-600/80 px-3 text-small text-foreground-200 transition hover:border-background-500 hover:text-foreground-50 disabled:cursor-wait disabled:opacity-60"
        >
          확인
        </button>
      ) : (
        <DoneLabel text="확인함" />
      )
    }
    if (!NEEDS_RESPONSE.includes(n.kind)) return <DoneLabel text="확인함" />
    if (n.unread && can.respond) {
      return (
        <div className="flex items-center gap-1.5">
          <button
            type="button"
            disabled={respond.isPending}
            onClick={() => respond.mutate({ id: n.id, response: '작업 필요' })}
            className="h-8 cursor-pointer whitespace-nowrap rounded-md bg-foreground-50 px-3 text-small font-medium text-background-950 transition hover:bg-foreground-100 disabled:opacity-60"
          >
            작업 필요
          </button>
          <button
            type="button"
            disabled={respond.isPending}
            onClick={() => respond.mutate({ id: n.id, response: '작업 불필요' })}
            className="h-8 cursor-pointer whitespace-nowrap rounded-md border border-background-600/80 px-3 text-small text-foreground-200 transition hover:border-background-500 hover:text-foreground-50 disabled:opacity-60"
          >
            작업 불필요
          </button>
        </div>
      )
    }
    return <DoneLabel text={`${n.response ?? '응답'} 완료`} tone="text-accent-400" />
  }

  return (
    <Page
      title="변경 알림"
      actions={<SegmentedTabs items={tabs} value={tab} onChange={setTab} label="알림 구분" />}
    >
      {tab === 'received' && (
        <>
          <SegmentedTabs
            items={receivedFilters}
            value={receivedFilter}
            onChange={setReceivedFilter}
            label="받은 알림 거르기"
          />
          {receivedQuery.isLoading && <SkeletonRows rows={5} />}
          {receivedQuery.isError && (
            <QueryError
              message="받은 알림을 불러오지 못했습니다."
              onRetry={() => receivedQuery.refetch()}
            />
          )}
          {receivedQuery.isSuccess && (
            <section className="panel overflow-hidden">
              {receivedItems.length === 0 ? (
                <EmptyState
                  icon="ri-check-double-line"
                  iconColor="text-accent-400"
                  message={
                    receivedFilter === 'todo'
                      ? '처리할 알림이 없습니다.'
                      : '해당하는 알림이 없습니다.'
                  }
                />
              ) : (
                <ul className="divide-y divide-background-700/60">
                  {receivedItems.map((n) => {
                    const kind = KIND_ICON[n.kind]
                    return (
                      <li
                        key={n.id}
                        className={`flex flex-col gap-3 px-5 py-4 md:flex-row md:items-start md:gap-4 ${n.unread ? '' : 'opacity-70 transition hover:opacity-100'}`}
                      >
                        <span className="relative hidden shrink-0 md:block">
                          <span
                            aria-hidden
                            className={`flex h-9 w-9 items-center justify-center rounded-sm ${kind.className}`}
                          >
                            <i className={`${kind.icon} text-lead`} />
                          </span>
                          {n.unread && (
                            <span className="absolute -right-0.5 -top-0.5 h-2 w-2 rounded-full border border-background-900 bg-red-400" />
                          )}
                        </span>
                        <div className="min-w-0 flex-1">
                          <div className="flex flex-wrap items-center gap-x-2 gap-y-1 text-small">
                            <span className="text-foreground-400">
                              {NOTIFICATION_KIND_LABEL[n.kind]}
                            </span>
                            <span className="text-foreground-600">· {n.time}</span>
                            {n.overdue && (
                              <Badge tone="warning" icon="ri-alarm-warning-line">
                                {n.reminded ? '2일 경과 · 리마인드' : '2일 경과'}
                              </Badge>
                            )}
                          </div>
                          <Link
                            to={n.href}
                            className="mt-1 block cursor-pointer truncate text-subtitle font-medium text-foreground-50 transition hover:text-primary-300"
                          >
                            {n.title}
                          </Link>
                          {n.summary.length > 0 && <SummaryLines lines={n.summary} />}
                          <div className="mt-2.5 flex flex-wrap items-center gap-3 text-small">
                            <Link
                              to={n.href}
                              className="flex cursor-pointer items-center gap-0.5 text-foreground-400 transition hover:text-primary-200"
                            >
                              변경 보기 <i className="ri-arrow-right-s-line" />
                            </Link>
                            {/* 변경 요청 대화상자는 문서 ID 가 필요하다. 백엔드 알림에 document_id 가 오면 열린다 */}
                            {NEEDS_RESPONSE.includes(n.kind) && n.docId && (
                              <button
                                type="button"
                                onClick={() => setRequestTarget(n)}
                                className="cursor-pointer text-foreground-400 transition hover:text-primary-200"
                              >
                                변경 요청
                              </button>
                            )}
                          </div>
                        </div>
                        <div className="shrink-0 md:pt-6">{renderAction(n)}</div>
                      </li>
                    )
                  })}
                </ul>
              )}
            </section>
          )}
        </>
      )}

      {tab === 'sent' && (
        <>
          <SegmentedTabs
            items={sentFilters}
            value={sentFilter}
            onChange={setSentFilter}
            label="보낸 변경 거르기"
          />
          {sentQuery.isLoading && <SkeletonRows rows={5} />}
          {sentQuery.isError && (
            <QueryError
              message="보낸 변경을 불러오지 못했습니다."
              onRetry={() => sentQuery.refetch()}
            />
          )}
          {sentQuery.isSuccess && (
            <section className="panel overflow-hidden">
              <div className="hidden grid-cols-[minmax(0,1fr)_200px_220px_24px] gap-6 border-b border-background-700/60 px-5 py-2.5 text-caption text-foreground-500 lg:grid">
                <span>변경</span>
                <span>영향 팀 확인</span>
                <span>미확인 팀</span>
                <span />
              </div>
              {sentItems.length === 0 ? (
                <EmptyState
                  icon="ri-upload-cloud-2-line"
                  iconColor="text-foreground-500"
                  message={
                    sentFilter === 'progress'
                      ? '확인을 기다리는 변경이 없습니다.'
                      : '보낸 변경이 없습니다.'
                  }
                />
              ) : (
                <ul className="divide-y divide-background-700/60">
                  {sentItems.map((change) => {
                    // 수신자 없는 팀은 응답할 사람이 없어 분모에서 뺀다
                    const answerable = change.targetTeams.filter((t) => t.state !== 'none')
                    const doneCount = answerable.filter((t) => t.state === 'done').length
                    const pendingTeams = answerable.filter((t) => t.state === 'pending')
                    const allDone = change.status === '확인 완료'
                    const ratio = answerable.length > 0 ? doneCount / answerable.length : 0
                    return (
                      <li key={change.id}>
                        <button
                          type="button"
                          onClick={() => setOpenChange(change)}
                          aria-haspopup="dialog"
                          className="group grid w-full cursor-pointer grid-cols-1 gap-3 px-5 py-4 text-left transition hover:bg-background-800/50 lg:grid-cols-[minmax(0,1fr)_200px_220px_24px] lg:items-center lg:gap-6"
                        >
                          <span className="min-w-0">
                            <span className="flex items-baseline gap-2">
                              <span className="truncate text-body font-medium text-foreground-100 transition group-hover:text-primary-200">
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
                          <span className="flex items-center gap-3">
                            {change.status === '수신자 없음' ? (
                              <span className="text-small text-foreground-500">수신자 없음</span>
                            ) : (
                              <>
                                <span
                                  aria-hidden
                                  className="h-1.5 flex-1 overflow-hidden rounded-full bg-background-800"
                                >
                                  <span
                                    className={`block h-full rounded-full ${allDone ? 'bg-accent-400' : 'bg-primary-500'}`}
                                    style={{ width: `${Math.round(ratio * 100)}%` }}
                                  />
                                </span>
                                <span
                                  className={`w-12 text-right text-small tabular-nums ${allDone ? 'text-accent-400' : 'text-foreground-300'}`}
                                >
                                  {doneCount}/{answerable.length}
                                </span>
                              </>
                            )}
                          </span>
                          <span className="truncate text-small text-foreground-400">
                            {pendingTeams.length === 0
                              ? '—'
                              : pendingTeams.map((t) => t.name).join(', ')}
                          </span>
                          <i className="ri-arrow-right-s-line hidden text-subtitle text-foreground-600 transition group-hover:text-foreground-300 lg:block" />
                        </button>
                      </li>
                    )
                  })}
                </ul>
              )}
            </section>
          )}
        </>
      )}

      {openChange && <SentDetailDrawer change={openChange} onClose={() => setOpenChange(null)} />}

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
    </Page>
  )
}

function DoneLabel({ text, tone = 'text-foreground-500' }: { text: string; tone?: string }) {
  return (
    <span className={`flex items-center gap-1 whitespace-nowrap text-small ${tone}`}>
      <i className="ri-check-double-line" /> {text}
    </span>
  )
}

export default NotificationsPage
