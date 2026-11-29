import type { SelectHTMLAttributes } from 'react'

interface SelectBoxProps extends SelectHTMLAttributes<HTMLSelectElement> {
  // 목록 안 작은 선택(팀장 바꾸기 등)은 높이 32px
  compact?: boolean
  // 바깥 너비 (기본: 칸 너비 전체)
  wrapperClassName?: string
}

// 셀렉트박스는 모두 이것을 쓴다. 브라우저 기본 화살표는 오른쪽 끝에 붙어서, 좌우 여백을 맞춘 아이콘으로 바꾼다
function SelectBox({ compact = false, wrapperClassName = 'block w-full', ...props }: SelectBoxProps) {
  return (
    <span className={`relative ${wrapperClassName}`}>
      <select
        {...props}
        className={`w-full cursor-pointer appearance-none rounded-md border border-background-600/70 bg-background-800/50 text-foreground-100 outline-none transition hover:border-background-500 focus:border-primary-500/60 disabled:cursor-default disabled:opacity-60 ${compact ? 'h-8 pl-2.5 pr-8 text-small' : 'h-10 pl-3 pr-10 text-body'}`}
      />
      <i
        className={`ri-arrow-down-s-line pointer-events-none absolute top-1/2 -translate-y-1/2 text-foreground-500 ${compact ? 'right-2.5 text-lead' : 'right-3 text-subtitle'}`}
        aria-hidden
      />
    </span>
  )
}

export default SelectBox
