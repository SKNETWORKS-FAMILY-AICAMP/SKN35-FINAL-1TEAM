import { useQuery } from '@tanstack/react-query'
import { Navigate, Outlet, useLocation } from 'react-router'

import { authQueries } from '../../api/auth'
import { ApiError, tokenStorage } from '../../api/client'
import { useLogout, useRestoredPageGuard } from '../../hooks/useAuth'
import { useApplyTheme } from '../../hooks/useTheme'
import StandaloneShell from './StandaloneShell'
import { QueryError, SkeletonRows } from '../QueryState'

// 프로젝트 생성·초대 수락처럼 참여 중인 프로젝트가 없어도 열려야 하는 화면 (로그인만 필요)
function StandaloneLayout() {
  const location = useLocation()
  const logout = useLogout()
  const hasToken = !!tokenStorage.get()
  const me = useQuery({ ...authQueries.me(), enabled: hasToken })
  useApplyTheme()
  useRestoredPageGuard()

  const expired = hasToken && me.error instanceof ApiError && me.error.status === 401
  if (!hasToken || expired) {
    return <Navigate to="/login" replace state={{ from: location.pathname, expired }} />
  }
  if (!me.data) return <main className="mx-auto max-w-xl p-6 pt-20">
    {me.isError ? <QueryError onRetry={() => void me.refetch()} /> : <SkeletonRows rows={4} />}
  </main>

  return (
    <StandaloneShell userName={me.data.name} onLogout={logout}>
      <Outlet />
    </StandaloneShell>
  )
}

export default StandaloneLayout
