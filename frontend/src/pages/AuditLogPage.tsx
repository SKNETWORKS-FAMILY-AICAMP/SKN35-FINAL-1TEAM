import { useInfiniteQuery } from '@tanstack/react-query'
import { useState } from 'react'
import { Navigate } from 'react-router'

import { governanceQueries, type AuditLog, type AuditLogFilter } from '../api/governance'
import Badge from '../components/Badge'
import { useCurrentUser } from '../hooks/useAuth'
import { useDebouncedValue } from '../hooks/useDebouncedValue'

// 지금 기록하는 분류만 둔다 (확인·변경 요청, 특수 기록, AI 추론 로그는 기록이 생기면 추가)
const CATEGORIES: { key: AuditLogFilter['category']; label: string }[] = [
  { key: null, label: '전체' },
  { key: 'SUBMISSION', label: '업로드·승인·반려' },
  { key: 'ACCESS', label: '열람·다운로드' },
]

function formatTime(iso: string) {
  return new Date(iso).toLocaleString('ko-KR', {
    month: '2-digit',
    day: '2-digit',
    hour: '2-digit',
    minute: '2-digit',
  })
}

function AiDiff({ ai }: { ai: NonNullable<AuditLog['ai']> }) {
  return (
    <div className="mt-2 rounded-md border border-background-700/70 bg-background-900/40 p-3">
      <p className="text-caption text-foreground-500">AI 제안</p>
      <p className="mt-0.5 text-small text-foreground-300">{ai.suggested.join(', ')}</p>
      {(ai.added.length > 0 || ai.removed.length > 0) && (
        <div className="mt-2 flex flex-wrap gap-1.5">
          {ai.added.map((team) => (
            <Badge key={`add-${team}`} tone="accent">
              + {team}
            </Badge>
          ))}
          {ai.removed.map((team) => (
            <Badge key={`remove-${team}`} tone="warning">
              − {team}
            </Badge>
          ))}
        </div>
      )}
      {ai.reason && <p className="mt-2 text-caption text-foreground-500">사유 · {ai.reason}</p>}
    </div>
  )
}

// 누가 언제 무엇을 했는지와 AI 판정을 사람이 어떻게 고쳤는지 (기획서 4장 "감사 로그")
function AuditLogPage() {
  const { project, can } = useCurrentUser()
  const [category, setCategory] = useState<AuditLogFilter['category']>(null)
  const [keyword, setKeyword] = useState('')
  // 분류·검색은 서버에서 거른다 (기록이 많아 화면에 다 받아오지 않음)
  const q = useDebouncedValue(keyword.trim(), 300)
  const { data, hasNextPage, fetchNextPage, isFetchingNextPage, isPending, isError } =
    useInfiniteQuery({
      ...governanceQueries.auditLogs(project.project_id, { category, q }),
      enabled: can.viewAudit,
    })

  if (!can.viewAudit) return <Navigate to="/dashboard" replace />

  const logs = data?.pages.flat() ?? []

  return (
    <div className="mx-auto w-full max-w-[1120px] space-y-6 pb-16">
      <section className="animate-fade-up">
        <p className="overline">{project.name} · 감사 로그</p>
        <h1 className="mt-4 text-[30px] font-light leading-[1.15] tracking-[-0.03em] text-foreground-50 md:text-[38px]">
          감사 · 추론 로그
        </h1>
        <p className="mt-3 max-w-2xl text-lead leading-[1.8] text-foreground-400">
          HEAD 문서 열람·다운로드와 업로드·승인·반려 기록을 남깁니다. 자기 승인과 승인 없는
          덮어쓰기는 따로 표시합니다.
        </p>
      </section>

      <section className="flex flex-wrap items-center gap-3">
        <div className="flex flex-wrap items-center gap-1 rounded-full border border-background-700/70 bg-background-900/60 p-1">
          {CATEGORIES.map((item) => (
            <button
              key={item.key}
              type="button"
              onClick={() => setCategory(item.key)}
              aria-pressed={category === item.key}
              className={`h-7 cursor-pointer whitespace-nowrap rounded-full px-3 text-small transition ${category === item.key ? 'bg-foreground-50 text-background-950' : 'text-foreground-400 hover:text-foreground-100'}`}
            >
              {item.label}
            </button>
          ))}
        </div>
        <input
          value={keyword}
          onChange={(e) => setKeyword(e.target.value)}
          placeholder="사람·문서·내용 검색"
          className="h-9 min-w-[200px] flex-1 rounded-md border border-background-600/70 bg-background-800/50 px-3 text-body text-foreground-100 outline-none transition placeholder:text-foreground-600 focus:border-primary-500/60 md:max-w-[280px]"
        />
        <span className="ml-auto text-caption text-foreground-500">
          {logs.length}건{hasNextPage ? '+' : ''}
        </span>
      </section>

      <section className="panel divide-y divide-background-800/70">
        {logs.length === 0 && (
          <p className="px-5 py-12 text-center text-body text-foreground-500">
            {isPending ? '불러오는 중…' : isError ? '기록을 불러오지 못했습니다.' : '기록이 없습니다.'}
          </p>
        )}
        {logs.map((log) => (
          <article key={log.id} className="grid grid-cols-1 gap-2 px-5 py-4 md:grid-cols-[120px_1fr]">
            <time dateTime={log.at} className="text-small text-foreground-500">
              {formatTime(log.at)}
            </time>
            <div className="min-w-0">
              <div className="flex flex-wrap items-center gap-2">
                <span className="text-body text-foreground-100">{log.actor}</span>
                <span className="text-body text-foreground-400">{log.action}</span>
                <span className="text-body text-foreground-200">· {log.target}</span>
                {log.flag && <Badge tone="warning">{log.flag}</Badge>}
              </div>
              <p className="mt-1 text-small leading-relaxed text-foreground-400">{log.detail}</p>
              {log.ai && <AiDiff ai={log.ai} />}
            </div>
          </article>
        ))}
      </section>

      {hasNextPage && (
        <div className="flex justify-center">
          <button
            type="button"
            onClick={() => fetchNextPage()}
            disabled={isFetchingNextPage}
            className="h-9 cursor-pointer rounded-md border border-background-600/70 px-4 text-small text-foreground-400 transition hover:text-foreground-100 disabled:cursor-default disabled:opacity-60"
          >
            {isFetchingNextPage ? '불러오는 중…' : '더 보기'}
          </button>
        </div>
      )}
    </div>
  )
}

export default AuditLogPage
