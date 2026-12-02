import { useQuery } from '@tanstack/react-query'
import { Link, Navigate, Outlet, useLocation } from 'react-router'

import { authQueries } from '../../api/auth'
import { tokenStorage } from '../../api/client'
import { useLogout } from '../../hooks/useAuth'
import { useApplyTheme } from '../../hooks/useTheme'

// 프로젝트 생성·초대 수락처럼 참여 중인 프로젝트가 없어도 열려야 하는 화면 (로그인만 필요)
function StandaloneLayout() {
  const location = useLocation()
  const logout = useLogout()
  const hasToken = !!tokenStorage.get()
  const me = useQuery({ ...authQueries.me(), enabled: hasToken })
  useApplyTheme()

  if (!hasToken || me.isError) {
    return <Navigate to="/login" replace state={{ from: location.pathname }} />
  }
  if (!me.data) return null

  return (
    <div className="min-h-screen text-foreground-100">
      <header className="flex h-16 items-center justify-between border-b border-background-700/60 px-4 md:px-8">
        <Link to="/dashboard" className="flex items-center gap-2.5">
          <span className="flex h-8 w-8 items-center justify-center rounded-md border border-primary-500/30 bg-primary-500/10 text-body font-semibold text-primary-300">
            헤
          </span>
          <span className="text-subtitle font-semibold text-foreground-50">헤디</span>
        </Link>
        <div className="flex items-center gap-3">
          <span className="text-small text-foreground-400">{me.data.name}</span>
          <button
            type="button"
            onClick={logout}
            className="h-8 cursor-pointer rounded-md border border-background-600/80 px-3 text-small text-foreground-300 transition hover:bg-background-800/60"
          >
            로그아웃
          </button>
        </div>
      </header>
      <main className="mx-auto w-full max-w-[760px] px-4 py-10 md:py-14">
        <Outlet />
      </main>
    </div>
  )
}

export default StandaloneLayout
