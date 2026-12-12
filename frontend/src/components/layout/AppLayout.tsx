import { useQuery } from '@tanstack/react-query'
import { useCallback, useState } from 'react'
import { Navigate, Outlet, useLocation } from 'react-router'

import { authQueries } from '../../api/auth'
import { useLogout, useSession } from '../../hooks/useAuth'
import { useNotificationSocket } from '../../hooks/useNotificationSocket'
import { useApplyTheme } from '../../hooks/useTheme'
import { useToast } from '../../hooks/useToast'
import Toast from '../Toast'
import Header from './Header'
import NoProjectScreen from './NoProjectScreen'
import Sidebar from './Sidebar'
import StandaloneShell from './StandaloneShell'

// 참여 중인 프로젝트가 없어도 열려야 하는 화면 (사이드바는 프로젝트가 있어야 그린다)
const NO_PROJECT_PATHS = ['/admin']

function AppLayout() {
  const location = useLocation()
  const [mobileMenuOpen, setMobileMenuOpen] = useState(false)

  const session = useSession()
  const logout = useLogout()
  const { data: me } = useQuery(authQueries.me())
  useApplyTheme()
  const toast = useToast()
  const showReminder = toast.show
  useNotificationSocket(
    useCallback(
      (count: number) => showReminder(`응답하지 않은 변경 알림 ${count}건이 2일 지났습니다`),
      [showReminder],
    ),
  )

  if (session.unauthenticated) {
    return <Navigate to="/login" replace state={{ from: location.pathname }} />
  }
  if (session.noProject) {
    // 프로젝트가 없는 ADMIN 도 회사 관리는 열 수 있게 사이드바 없는 틀로 보여 준다
    if (me && NO_PROJECT_PATHS.some((path) => location.pathname.startsWith(path))) {
      return (
        <StandaloneShell userName={me.name} onLogout={logout} width="max-w-[1120px]">
          <Outlet />
        </StandaloneShell>
      )
    }
    return <NoProjectScreen onLogout={logout} />
  }
  if (!session.ready) return null

  const closeMenu = () => setMobileMenuOpen(false)

  return (
    <div className="min-h-screen text-foreground-100">
      <aside className="fixed left-0 top-0 z-30 hidden h-screen w-[252px] border-r border-background-700/70 bg-background-950/80 backdrop-blur-xl lg:block">
        <Sidebar onNavigate={closeMenu} />
      </aside>

      {mobileMenuOpen && (
        <div className="fixed inset-0 z-50 lg:hidden">
          <div
            className="absolute inset-0 bg-background-950/75 backdrop-blur-xs"
            onClick={closeMenu}
          />
          <aside className="absolute left-0 top-0 h-full w-[272px] border-r border-background-700 bg-background-950">
            <Sidebar onNavigate={closeMenu} />
          </aside>
        </div>
      )}

      <div className="lg:pl-[252px]">
        <Header onOpenMenu={() => setMobileMenuOpen(true)} />
        <main className="mx-auto w-full max-w-[1440px] px-4 py-6 md:px-8 md:py-8">
          <Outlet />
        </main>
      </div>
      <Toast message={toast.message} textSize="text-small" />
    </div>
  )
}

export default AppLayout
