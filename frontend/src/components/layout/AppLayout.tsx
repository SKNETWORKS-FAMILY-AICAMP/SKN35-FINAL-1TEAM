import { useQuery } from '@tanstack/react-query'
import { useEffect, useMemo, useState } from 'react'
import { Navigate, Outlet, useLocation } from 'react-router'

import { authQueries } from '../../api/auth'
import { useLogout, useSession } from '../../hooks/useAuth'
import { useNotificationSocket } from '../../hooks/useNotificationSocket'
import { useApplyTheme } from '../../hooks/useTheme'
import { useLiveToasts } from '../../hooks/useLiveToasts'
import LiveToasts from '../LiveToasts'
import Header from './Header'
import NoProjectScreen from './NoProjectScreen'
import Sidebar from './Sidebar'
import StandaloneShell from './StandaloneShell'

// 참여 중인 프로젝트가 없어도 열려야 하는 화면 (사이드바는 프로젝트가 있어야 그린다)
const NO_PROJECT_PATHS = ['/admin']

// 데스크톱 사이드바 접힘 상태는 브라우저에 남겨 다음 방문에도 유지한다
const SIDEBAR_KEY = 'heady.sidebarCollapsed'

function useSidebarCollapsed() {
  const [collapsed, setCollapsed] = useState(() => {
    try {
      return localStorage.getItem(SIDEBAR_KEY) === '1'
    } catch {
      return false
    }
  })
  useEffect(() => {
    try {
      localStorage.setItem(SIDEBAR_KEY, collapsed ? '1' : '0')
    } catch {
      // 저장소를 못 쓰는 환경(사생활 보호 모드 등)에서는 이번 방문에만 유지한다
    }
  }, [collapsed])
  // ⌘\ / Ctrl+\ 로 접고 편다 (데스크톱 사이드바가 보일 때만 의미가 있다)
  useEffect(() => {
    const onKeyDown = (e: KeyboardEvent) => {
      if ((e.metaKey || e.ctrlKey) && e.key === '\\') {
        e.preventDefault()
        setCollapsed((c) => !c)
      }
    }
    window.addEventListener('keydown', onKeyDown)
    return () => window.removeEventListener('keydown', onKeyDown)
  }, [])
  return [collapsed, () => setCollapsed((c) => !c)] as const
}

function AppLayout() {
  const location = useLocation()
  const [mobileMenuOpen, setMobileMenuOpen] = useState(false)
  const [sidebarCollapsed, toggleSidebar] = useSidebarCollapsed()

  const session = useSession()
  const logout = useLogout()
  const { data: me } = useQuery(authQueries.me())
  useApplyTheme()
  // 실시간 알림은 오른쪽 위 토스트로. 알림 페이지를 보고 있을 때는 목록이 바로 갱신되니 띄우지 않는다
  const live = useLiveToasts()
  const onNotificationsPage = location.pathname.startsWith('/notifications')
  const { push: pushLive, pushReminder } = live
  useNotificationSocket(
    useMemo(
      () => ({
        onReminder: onNotificationsPage ? undefined : pushReminder,
        onNotification: onNotificationsPage ? undefined : pushLive,
      }),
      [onNotificationsPage, pushLive, pushReminder],
    ),
  )

  // 모바일 메뉴가 열려 있는 동안 Esc 로 닫고, 뒤 페이지는 스크롤되지 않게 막는다
  useEffect(() => {
    if (!mobileMenuOpen) return
    const onKeyDown = (e: KeyboardEvent) => {
      if (e.key === 'Escape') setMobileMenuOpen(false)
    }
    const prevOverflow = document.body.style.overflow
    document.body.style.overflow = 'hidden'
    window.addEventListener('keydown', onKeyDown)
    return () => {
      document.body.style.overflow = prevOverflow
      window.removeEventListener('keydown', onKeyDown)
    }
  }, [mobileMenuOpen])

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
    <div className="app-bg min-h-screen text-foreground-100">
      <aside
        className={`fixed left-0 top-0 z-30 hidden h-screen border-r border-background-700/70 bg-background-950/80 backdrop-blur-xl transition-[width] duration-200 motion-reduce:transition-none lg:block ${sidebarCollapsed ? 'w-[72px]' : 'w-[252px]'}`}
      >
        <Sidebar
          onNavigate={closeMenu}
          collapsed={sidebarCollapsed}
          onToggleCollapse={toggleSidebar}
        />
      </aside>

      {mobileMenuOpen && (
        <div
          className="fixed inset-0 z-50 lg:hidden"
          role="dialog"
          aria-modal="true"
          aria-label="메뉴"
        >
          <div
            className="absolute inset-0 bg-background-950/75 backdrop-blur-xs"
            onClick={closeMenu}
          />
          <aside className="absolute left-0 top-0 h-full w-[272px] border-r border-background-700 bg-background-950">
            <Sidebar onNavigate={closeMenu} onClose={closeMenu} />
          </aside>
        </div>
      )}

      <div
        className={`transition-[padding] duration-200 motion-reduce:transition-none ${sidebarCollapsed ? 'lg:pl-[72px]' : 'lg:pl-[252px]'}`}
      >
        <Header onOpenMenu={() => setMobileMenuOpen(true)} />
        <main className="mx-auto w-full max-w-[1440px] px-4 py-6 md:px-8 md:py-8">
          <Outlet />
        </main>
      </div>
      <LiveToasts items={live.items} onDismiss={live.dismiss} onPause={live.setPaused} />
    </div>
  )
}

export default AppLayout
