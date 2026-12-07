interface PaginationProps {
  page: number // 1부터
  totalPages: number
  onChange: (page: number) => void
}

// 현재 쪽 앞뒤로 이만큼만 번호를 보여 주고 나머지는 … 로 줄인다
const SIBLINGS = 1

function pageItems(page: number, totalPages: number): (number | 'gap')[] {
  const items: (number | 'gap')[] = []
  for (let p = 1; p <= totalPages; p++) {
    if (p === 1 || p === totalPages || Math.abs(p - page) <= SIBLINGS) {
      items.push(p)
    } else if (items[items.length - 1] !== 'gap') {
      items.push('gap')
    }
  }
  return items
}

const buttonClass =
  'flex h-8 min-w-8 cursor-pointer items-center justify-center rounded-md px-2 text-small transition disabled:cursor-default disabled:opacity-40'

function Pagination({ page, totalPages, onChange }: PaginationProps) {
  if (totalPages <= 1) return null

  return (
    <nav aria-label="페이지" className="flex items-center justify-center gap-1">
      <button
        type="button"
        disabled={page === 1}
        onClick={() => onChange(page - 1)}
        aria-label="이전 페이지"
        className={`${buttonClass} text-foreground-400 hover:bg-background-800/70 hover:text-foreground-100`}
      >
        <i className="ri-arrow-left-s-line text-subtitle" />
      </button>
      {pageItems(page, totalPages).map((item, i) =>
        item === 'gap' ? (
          <span key={`gap-${i}`} className="px-1 text-small text-foreground-600">
            …
          </span>
        ) : (
          <button
            key={item}
            type="button"
            onClick={() => onChange(item)}
            aria-current={item === page ? 'page' : undefined}
            className={`${buttonClass} ${item === page ? 'bg-foreground-50 font-medium text-background-950' : 'text-foreground-400 hover:bg-background-800/70 hover:text-foreground-100'}`}
          >
            {item}
          </button>
        ),
      )}
      <button
        type="button"
        disabled={page === totalPages}
        onClick={() => onChange(page + 1)}
        aria-label="다음 페이지"
        className={`${buttonClass} text-foreground-400 hover:bg-background-800/70 hover:text-foreground-100`}
      >
        <i className="ri-arrow-right-s-line text-subtitle" />
      </button>
    </nav>
  )
}

export default Pagination
