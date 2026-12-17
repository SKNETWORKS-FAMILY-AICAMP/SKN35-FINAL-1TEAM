export interface SegmentedTabItem<T extends string> {
  id: T
  label: string
  count?: number | string
}

interface SegmentedTabsProps<T extends string> {
  items: SegmentedTabItem<T>[]
  value: T
  onChange: (id: T) => void
  label: string
  className?: string
  // 폼 위 탭처럼 칸을 꽉 채워 같은 폭으로 나눈다
  fill?: boolean
}

// 화면 안 탭은 모두 이것을 쓴다.
// 라운드 규칙: 바깥 틀 10px(rounded-md) − 안쪽 여백 4px(p-1) = 안쪽 버튼 6px(rounded-sm)
// 높이는 입력창·선택 상자와 같은 40px(h-10)로 맞춰 필터 줄에서 나란히 선다
function SegmentedTabs<T extends string>({
  items,
  value,
  onChange,
  label,
  className = '',
  fill = false,
}: SegmentedTabsProps<T>) {
  return (
    <div
      role="tablist"
      aria-label={label}
      className={`${fill ? 'flex w-full' : 'inline-flex max-w-full'} h-10 items-center gap-0.5 overflow-x-auto rounded-md border border-background-700/70 bg-background-900/60 p-1 ${className}`}
    >
      {items.map((item) => {
        const active = item.id === value
        return (
          <button
            key={item.id}
            type="button"
            role="tab"
            aria-selected={active}
            onClick={() => onChange(item.id)}
            className={`flex h-[30px] ${fill ? 'flex-1 justify-center' : 'shrink-0'} cursor-pointer items-center gap-1.5 whitespace-nowrap rounded-sm px-3 text-small transition ${active ? 'bg-background-700 font-medium text-foreground-50 shadow-[0_1px_2px_rgb(0_0_0/0.25)]' : 'text-foreground-400 hover:text-foreground-100'}`}
          >
            {item.label}
            {item.count != null && (
              <span
                className={`tabular-nums ${active ? 'text-primary-300' : 'text-foreground-600'}`}
              >
                {item.count}
              </span>
            )}
          </button>
        )
      })}
    </div>
  )
}

export default SegmentedTabs
