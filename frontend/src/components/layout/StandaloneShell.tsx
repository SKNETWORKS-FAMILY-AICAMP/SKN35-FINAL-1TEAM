import type { ReactNode } from 'react'
import { Link } from 'react-router'

interface StandaloneShellProps {
  userName: string
  onLogout: () => void
  // 본문 최대 폭 (기본: 폼 화면 폭)
  width?: string
  children: ReactNode
}

// 사이드바 없이 로고·로그아웃만 있는 화면 틀 (참여 중인 프로젝트가 없을 때)
function StandaloneShell({
  userName,
  onLogout,
  width = 'max-w-[760px]',
  children,
}: StandaloneShellProps) {
  return (
    <div className="min-h-screen text-foreground-100">
      <header className="flex h-16 items-center justify-between border-b border-background-700/60 px-4 md:px-8">
        <Link to="/dashboard" className="flex items-center gap-2.5">
          <span className="flex h-8 w-8 items-center justify-center rounded-md border border-primary-500/30 bg-primary-500/10 text-body font-semibold text-primary-300">
            H
          </span>
          <span className="text-subtitle font-semibold tracking-[0.04em] text-foreground-50">
            HEADY
          </span>
        </Link>
        <div className="flex items-center gap-3">
          <span className="text-small text-foreground-400">{userName}</span>
          <button
            type="button"
            onClick={onLogout}
            className="h-8 cursor-pointer rounded-md border border-background-600/80 px-3 text-small text-foreground-300 transition hover:bg-background-800/60"
          >
            로그아웃
          </button>
        </div>
      </header>
      <main className={`mx-auto w-full ${width} px-4 py-10 md:py-14`}>{children}</main>
    </div>
  )
}

export default StandaloneShell
