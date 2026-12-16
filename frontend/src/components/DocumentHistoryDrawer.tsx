import { useQuery } from '@tanstack/react-query'
import { useState } from 'react'
import { Link } from 'react-router'

import { ApiError } from '../api/client'
import {
  historyQueries,
  type DocumentHistoryEvent,
  type DocumentHistoryType,
} from '../api/documents'
import Drawer from './Drawer'
import { QueryError, SkeletonRows } from './QueryState'
import SegmentedTabs, { type SegmentedTabItem } from './SegmentedTabs'

// 문서 이력 사이드 패널. 목록에서 문서를 보다가 열고 닫아도 흐름이 끊기지 않게 모달 대신 옆에서 연다
type Filter = 'all' | 'version' | 'request'

const VERSION_TYPES: DocumentHistoryType[] = [
  'SUBMITTED',
  'APPROVED',
  'REJECTED',
  'CANCELED',
  'APPROVER_CHANGED',
  'AUTO_APPLIED',
]

const EVENT_STYLE: Record<DocumentHistoryType, { icon: string; className: string; label: string }> =
  {
    SUBMITTED: {
      icon: 'ri-upload-cloud-2-line',
      className: 'bg-background-700 text-foreground-200',
      label: '승인 요청',
    },
    APPROVED: {
      icon: 'ri-checkbox-circle-line',
      className: 'bg-accent-500/15 text-accent-300',
      label: '승인',
    },
    REJECTED: {
      icon: 'ri-close-circle-line',
      className: 'bg-red-400/15 text-red-300',
      label: '반려',
    },
    CANCELED: {
      icon: 'ri-arrow-go-back-line',
      className: 'bg-background-700 text-foreground-400',
      label: '제출 취소',
    },
    APPROVER_CHANGED: {
      icon: 'ri-user-shared-line',
      className: 'bg-background-700 text-foreground-300',
      label: '승인권자 변경',
    },
    AUTO_APPLIED: {
      icon: 'ri-flashlight-line',
      className: 'bg-primary-500/15 text-primary-200',
      label: '자동 반영(경미)',
    },
    CHANGE_REQUESTED: {
      icon: 'ri-chat-forward-line',
      className: 'bg-amber-400/15 text-amber-300',
      label: '변경 요청',
    },
    CHANGE_REQUEST_CLOSED: {
      icon: 'ri-chat-check-line',
      className: 'bg-background-700 text-foreground-300',
      label: '변경 요청 닫힘',
    },
    GRADE_CHANGED: {
      icon: 'ri-lock-unlock-line',
      className: 'bg-background-700 text-foreground-300',
      label: '공개 범위 변경',
    },
  }

const timeFormat = new Intl.DateTimeFormat('ko-KR', {
  month: '2-digit',
  day: '2-digit',
  hour: '2-digit',
  minute: '2-digit',
  hour12: false,
})

function EventRow({ event, onNavigate }: { event: DocumentHistoryEvent; onNavigate: () => void }) {
  const style = EVENT_STYLE[event.type]
  return (
    <li className="group relative flex gap-3 pb-5 last:pb-0">
      {/* 세로 연결선: 마지막 줄에는 그리지 않는다 */}
      <span
        aria-hidden
        className="absolute bottom-0 left-[15px] top-8 w-px bg-background-700/70 group-last:hidden"
      />
      <span
        aria-hidden
        className={`relative flex h-8 w-8 shrink-0 items-center justify-center rounded-full ${style.className}`}
      >
        <i className={`${style.icon} text-body`} />
      </span>
      <div className="min-w-0 flex-1 pt-1">
        <p className="flex flex-wrap items-baseline gap-x-1.5 text-body">
          <span className="font-medium text-foreground-100">{style.label}</span>
          {event.version_number != null && (
            <span className="text-small text-primary-300">v{event.version_number}</span>
          )}
          <span className="text-small text-foreground-500">· {event.actor}</span>
        </p>
        <p className="mt-0.5 text-caption tabular-nums text-foreground-600">
          {timeFormat.format(new Date(event.at))}
        </p>
        {event.detail && (
          <p className="mt-1.5 text-small leading-relaxed text-foreground-400">{event.detail}</p>
        )}
        {event.version_id != null && (
          <Link
            to={`/versions/${event.version_id}`}
            onClick={onNavigate}
            className="mt-1.5 inline-flex cursor-pointer items-center gap-0.5 text-small text-foreground-400 transition hover:text-primary-200"
          >
            변경 보기 <i className="ri-arrow-right-s-line" />
          </Link>
        )}
      </div>
    </li>
  )
}

function DocumentHistoryDrawer({
  documentId,
  documentName,
  onClose,
}: {
  documentId: number
  documentName: string
  onClose: () => void
}) {
  const [filter, setFilter] = useState<Filter>('all')
  const query = useQuery(historyQueries.ofDocument(documentId))
  const events = query.data ?? []
  const versionEvents = events.filter((e) => VERSION_TYPES.includes(e.type))
  const requestEvents = events.filter(
    (e) => e.type === 'CHANGE_REQUESTED' || e.type === 'CHANGE_REQUEST_CLOSED',
  )
  const shown = filter === 'version' ? versionEvents : filter === 'request' ? requestEvents : events
  const filters: SegmentedTabItem<Filter>[] = [
    { id: 'all', label: '전체', count: events.length },
    { id: 'version', label: '버전', count: versionEvents.length },
    { id: 'request', label: '변경 요청', count: requestEvents.length },
  ]
  // 백엔드 API 가 아직 없으면 404 가 온다
  const notReady = query.error instanceof ApiError && query.error.status === 404

  return (
    <Drawer title={`${documentName} 이력`} onClose={onClose} width="sm:w-[440px]">
      <div className="space-y-5 px-5 py-5">
        <SegmentedTabs items={filters} value={filter} onChange={setFilter} label="이력 거르기" />
        {query.isLoading && <SkeletonRows rows={4} />}
        {query.isError &&
          (notReady ? (
            <p className="py-10 text-center text-body text-foreground-500">
              문서 이력은 준비 중입니다.
            </p>
          ) : (
            <QueryError
              compact
              message="이력을 불러오지 못했습니다."
              onRetry={() => query.refetch()}
            />
          ))}
        {query.isSuccess &&
          (shown.length === 0 ? (
            <p className="py-10 text-center text-body text-foreground-500">기록이 없습니다.</p>
          ) : (
            <ol>
              {shown.map((event) => (
                <EventRow key={event.id} event={event} onNavigate={onClose} />
              ))}
            </ol>
          ))}
      </div>
    </Drawer>
  )
}

export default DocumentHistoryDrawer
