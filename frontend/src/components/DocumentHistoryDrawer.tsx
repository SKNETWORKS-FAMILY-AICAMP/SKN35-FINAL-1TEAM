import { useInfiniteQuery } from '@tanstack/react-query'
import { useState } from 'react'
import { Link } from 'react-router'

import {
  historyQueries,
  type DocumentAccessAction,
  type DocumentAccessLog,
} from '../api/documents'
import Drawer from './Drawer'
import { QueryError, SkeletonRows } from './QueryState'
import SegmentedTabs, { type SegmentedTabItem } from './SegmentedTabs'

// 문서 이력 사이드 패널: 그 문서를 누가 언제 열람·다운로드했는지 (감사 로그와 같은 기록)
// 목록에서 문서를 보다가 열고 닫아도 흐름이 끊기지 않게 모달 대신 옆에서 연다
type Filter = 'all' | DocumentAccessAction

const FILTERS: SegmentedTabItem<Filter>[] = [
  { id: 'all', label: '전체' },
  { id: 'VIEW', label: '열람' },
  { id: 'DOWNLOAD', label: '다운로드' },
]

const ACTION_STYLE: Record<
  DocumentAccessAction,
  { icon: string; className: string; label: string }
> = {
  VIEW: {
    icon: 'ri-eye-line',
    className: 'bg-background-700 text-foreground-200',
    label: '열람',
  },
  DOWNLOAD: {
    icon: 'ri-download-2-line',
    className: 'bg-primary-500/15 text-primary-200',
    label: '다운로드',
  },
}

const timeFormat = new Intl.DateTimeFormat('ko-KR', {
  month: '2-digit',
  day: '2-digit',
  hour: '2-digit',
  minute: '2-digit',
  hour12: false,
})

function LogRow({ log, onNavigate }: { log: DocumentAccessLog; onNavigate: () => void }) {
  const style = ACTION_STYLE[log.action]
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
          <span className="font-medium text-foreground-100">{log.actor}</span>
          <span className="text-small text-foreground-400">{style.label}</span>
          {log.version_number != null && (
            <span className="text-small text-primary-300">v{log.version_number}</span>
          )}
          {log.channel !== 'WEB' && (
            <span className="text-caption text-foreground-500">· {log.channel}</span>
          )}
        </p>
        <p className="mt-0.5 text-caption tabular-nums text-foreground-600">
          {timeFormat.format(new Date(log.at))}
        </p>
        {log.file && (
          <p className="mt-1.5 truncate text-small text-foreground-400" title={log.file}>
            {log.file}
          </p>
        )}
        {log.version_id != null && (
          <Link
            to={`/versions/${log.version_id}`}
            onClick={onNavigate}
            className="mt-1.5 inline-flex cursor-pointer items-center gap-0.5 text-small text-foreground-400 transition hover:text-primary-200"
          >
            버전 보기 <i className="ri-arrow-right-s-line" />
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
  // 열람·다운로드는 서버에서 거른다 (기록이 많아 화면에 다 받아오지 않음)
  const query = useInfiniteQuery(
    historyQueries.ofDocument(documentId, filter === 'all' ? null : filter),
  )
  const logs = query.data?.pages.flat() ?? []

  return (
    <Drawer title={`${documentName} 이력`} onClose={onClose} width="sm:w-[440px]">
      <div className="space-y-5 px-5 py-5">
        <SegmentedTabs items={FILTERS} value={filter} onChange={setFilter} label="이력 거르기" />
        {query.isPending && <SkeletonRows rows={4} />}
        {query.isError && (
          <QueryError
            compact
            message="이력을 불러오지 못했습니다."
            onRetry={() => query.refetch()}
          />
        )}
        {query.isSuccess &&
          (logs.length === 0 ? (
            <p className="py-10 text-center text-body text-foreground-500">기록이 없습니다.</p>
          ) : (
            <ol>
              {logs.map((log) => (
                <LogRow key={log.id} log={log} onNavigate={onClose} />
              ))}
            </ol>
          ))}
        {query.hasNextPage && (
          <div className="flex justify-center">
            <button
              type="button"
              onClick={() => query.fetchNextPage()}
              disabled={query.isFetchingNextPage}
              className="h-9 cursor-pointer rounded-md border border-background-600/70 px-4 text-small text-foreground-400 transition hover:text-foreground-100 disabled:cursor-default disabled:opacity-60"
            >
              {query.isFetchingNextPage ? '불러오는 중…' : '더 보기'}
            </button>
          </div>
        )}
      </div>
    </Drawer>
  )
}

export default DocumentHistoryDrawer
