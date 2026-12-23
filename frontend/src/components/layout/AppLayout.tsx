import { useQuery } from '@tanstack/react-query'
import { useEffect, useMemo, useState } from 'react'
import { Navigate, Outlet, useLocation } from 'react-router'

import { authQueries } from '../../api/auth'
import { useLogout, useRestoredPageGuard, useSession } from '../../hooks/useAuth'
import { useNotificationSocket } from '../../hooks/useNotificationSocket'
import { useApplyTheme } from '../../hooks/useTheme'
import { useLiveToasts } from '../../hooks/useLiveToasts'
import { useDialog } from '../../hooks/useDialog'
import LiveToasts from '../LiveToasts'
import { QueryError, SkeletonRows } from '../QueryState'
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
  const mobileDialogRef = useDialog(() => setMobileMenuOpen(false), mobileMenuOpen && session.ready && !session.unauthenticated)
  const logout = useLogout()
  const { data: me } = useQuery({ ...authQueries.me(), enabled: !session.unauthenticated })
  useApplyTheme()
  useRestoredPageGuard()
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

  // 화면 너비가 바뀌어 데스크톱 메뉴가 나타나면 모바일 메뉴를 닫는다.
  useEffect(() => {
    if (!mobileMenuOpen) return
    const desktop = window.matchMedia('(min-width: 1024px)')
    const closeOnDesktop = () => { if (desktop.matches) setMobileMenuOpen(false) }
    desktop.addEventListener('change', closeOnDesktop)
    closeOnDesktop()
    return () => desktop.removeEventListener('change', closeOnDesktop)
  }, [mobileMenuOpen])

  if (session.unauthenticated) {
    const from = location.pathname + location.search
    return <Navigate to="/login" replace state={{ from, expired: session.expired }} />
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
  if (!session.ready) return (
    <main className="mx-auto max-w-xl p-6 pt-20">
      {session.error ? <QueryError message="프로젝트 정보를 불러오지 못했습니다." onRetry={session.retry} /> : <SkeletonRows rows={4} />}
      <button type="button" onClick={logout} className="mt-4 text-small text-foreground-400">로그아웃</button>
    </main>
  )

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
          ref={(element) => { mobileDialogRef.current = element }}
          tabIndex={-1}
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
