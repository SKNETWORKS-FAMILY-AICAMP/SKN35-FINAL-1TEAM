// 조회 상태 공용 표시: 불러오는 중(스켈레톤)과 불러오기 실패(다시 시도).
// 둘 다 없으면 화면이 빈 목록("~이 없습니다")을 보여 줘서, 로딩·실패가 "데이터 없음"처럼 보인다.

export function Skeleton({ className = '' }: { className?: string }) {
  return (
    <span
      aria-hidden
      className={`block animate-pulse rounded-sm bg-background-700/60 motion-reduce:animate-none ${className}`}
    />
  )
}

// 목록 자리 표시 (줄 n개)
export function SkeletonRows({ rows = 3, className = '' }: { rows?: number; className?: string }) {
  return (
    <div role="status" aria-label="불러오는 중" className={`space-y-3 ${className}`}>
      {Array.from({ length: rows }, (_, i) => (
        <div key={i} className="space-y-2 py-2">
          <Skeleton className="h-4 w-2/3" />
          <Skeleton className="h-3 w-1/3" />
        </div>
      ))}
    </div>
  )
}

// 카드 격자 자리 표시
export function SkeletonCards({ count = 6, className = '' }: { count?: number; className?: string }) {
  return (
    <div role="status" aria-label="불러오는 중" className={className}>
      {Array.from({ length: count }, (_, i) => (
        <div key={i} className="panel space-y-3 p-4">
          <div className="flex items-center gap-2">
            <Skeleton className="h-8 w-8" />
            <div className="flex-1 space-y-1.5">
              <Skeleton className="h-4 w-3/4" />
              <Skeleton className="h-3 w-1/3" />
            </div>
          </div>
          <Skeleton className="h-3 w-full" />
          <Skeleton className="h-3 w-5/6" />
        </div>
      ))}
    </div>
  )
}

interface QueryErrorProps {
  message?: string
  hint?: string | null // 큰 표시에서 아래 보조 문구. null 이면 숨긴다
  onRetry?: () => void
  compact?: boolean // 작은 영역(대시보드 칸 등) 안에서 쓸 때
}

export function QueryError({
  message = '데이터를 불러오지 못했습니다.',
  hint = '네트워크 상태를 확인한 뒤 다시 시도해 주세요.',
  onRetry,
  compact = false,
}: QueryErrorProps) {
  return (
    <div
      role="alert"
      className={
        compact
          ? 'flex flex-wrap items-center gap-2 py-3 text-body text-foreground-400'
          : 'panel flex flex-col items-center justify-center gap-2 py-14 text-center'
      }
    >
      {!compact && (
        <span className="flex h-10 w-10 items-center justify-center rounded-full border border-red-400/30 text-red-300">
          <i className="ri-error-warning-line text-lg" />
        </span>
      )}
      <p className={compact ? '' : 'text-lead text-foreground-300'}>
        {compact && <i className="ri-error-warning-line mr-1.5 text-red-300" />}
        {message}
      </p>
      {!compact && hint && <p className="text-small text-foreground-500">{hint}</p>}
      {onRetry && (
        <button
          type="button"
          onClick={onRetry}
          className="cursor-pointer text-small text-primary-300 transition hover:text-primary-200"
        >
          다시 시도
        </button>
      )}
    </div>
  )
}
