import type { ReactNode } from 'react'

interface PageProps {
  title: ReactNode
  // 제목 아래 한 줄 (프로젝트 상태 등). 제목 위치가 페이지마다 같도록 위가 아니라 아래에 둔다
  meta?: ReactNode
  // 제목 줄 오른쪽 (페이지 수준 동작·요약 지표)
  actions?: ReactNode
  children: ReactNode
}

// 로그인 뒤 모든 페이지의 틀. 폭은 AppLayout 의 main 하나로 정하고(페이지마다 따로 두지 않는다),
// 제목 위치·크기와 제목-본문 간격(24px)을 여기서 한 번에 맞춘다
function Page({ title, meta, actions, children }: PageProps) {
  return (
    <div className="space-y-6 pb-12">
      <header className="flex min-h-10 flex-col gap-3 md:flex-row md:items-start md:justify-between">
        <div className="min-w-0">
          <h1 className="truncate text-[24px] font-semibold leading-tight tracking-[-0.02em] text-foreground-50">
            {title}
          </h1>
          {meta && <p className="mt-1 text-small text-foreground-500">{meta}</p>}
        </div>
        {actions && <div className="flex shrink-0 flex-wrap items-center gap-2">{actions}</div>}
      </header>
      {children}
    </div>
  )
}

export default Page
