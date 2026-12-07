import { useQuery } from '@tanstack/react-query'
import { Navigate, Outlet, useLocation } from 'react-router'

import { authQueries } from '../../api/auth'
import { tokenStorage } from '../../api/client'
import { useLogout } from '../../hooks/useAuth'
import { useApplyTheme } from '../../hooks/useTheme'
import StandaloneShell from './StandaloneShell'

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
    <StandaloneShell userName={me.data.name} onLogout={logout}>
      <Outlet />
    </StandaloneShell>
  )
}

export default StandaloneLayout
