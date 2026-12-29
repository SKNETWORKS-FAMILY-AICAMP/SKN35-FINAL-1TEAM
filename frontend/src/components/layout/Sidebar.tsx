import { useQuery } from '@tanstack/react-query'
import { useEffect, useRef, useState } from 'react'
import { Link, useLocation, useNavigate } from 'react-router'

import { formatUnreadCount, notificationQueries } from '../../api/notifications'
import { PROJECT_CREATOR_LEVELS } from '../../api/organizations'
import { formatDate, PROJECT_STATUS_LABEL } from '../../api/project'
import { useCurrentUser, useLogout, useSwitchProject } from '../../hooks/useAuth'
import { useTheme } from '../../hooks/useTheme'
import InvitationList from '../InvitationList'

const IS_MAC = typeof navigator !== 'undefined' && /Mac|iPhone|iPad/.test(navigator.platform)
const TOGGLE_SHORTCUT = IS_MAC ? '⌘\\' : 'Ctrl+\\'

const WORKSPACE_MENU = [
  { to: '/dashboard', label: '대시보드', icon: 'ri-dashboard-line' },
  { to: '/overview', label: '전체 현황', icon: 'ri-bar-chart-box-line', pmOnly: true },
  { to: '/documents', label: 'HEAD 문서', icon: 'ri-file-shield-2-line' },
  { to: '/notifications', label: '변경 알림', icon: 'ri-notification-3-line' },
  { to: '/submit', label: '문서 업로드', icon: 'ri-upload-cloud-2-line' },
  { to: '/assistant', label: 'AI 어시스턴트', icon: 'ri-sparkling-2-line' },
]

// /connections 는 메뉴 줄이 아니라 아래 계정 줄의 아이콘이지만, 다른 메뉴가 켜져 보이지 않도록 넣어 둔다
const MENU_PATHS = [
  ...WORKSPACE_MENU.map((item) => item.to),
  '/settings',
  '/admin',
  '/audit',
  '/connections',
]
const LAST_MENU_KEY = 'heady.lastMenu'

// 지금 주소가 속한 메뉴. 메뉴에 없는 상세 화면(/versions/:id 등)은 들어오기 직전 메뉴를 그대로 켜 둔다
function useActiveMenu() {
  const { pathname } = useLocation()
  const direct = MENU_PATHS.find((to) => pathname === to || pathname.startsWith(`${to}/`))
  const [last, setLast] = useState(() => sessionStorage.getItem(LAST_MENU_KEY) ?? '/documents')
  if (direct && direct !== last) setLast(direct)
  useEffect(() => {
    sessionStorage.setItem(LAST_MENU_KEY, last)
  }, [last])
  return direct ?? last
}

interface SidebarProps {
  onNavigate: () => void
  // 데스크톱에서만 넘긴다. 접힌 사이드바는 아이콘만 보이고 메뉴 이름은 툴팁으로 보인다
  collapsed?: boolean
  onToggleCollapse?: () => void
  // 모바일 서랍에서만 넘긴다. 로고 줄 오른쪽에 닫기 버튼이 생긴다
  onClose?: () => void
}

function navItemClass(isActive: boolean, collapsed: boolean) {
  return `group relative flex cursor-pointer items-center gap-2.5 rounded-md py-2.5 text-lead transition lg:py-2 ${collapsed ? 'justify-center px-0' : 'px-2.5'} ${isActive ? 'bg-primary-500/10 text-primary-200' : 'text-foreground-300 hover:bg-background-800/70 hover:text-foreground-100'}`
}

function SectionLabel({ children, collapsed }: { children: string; collapsed: boolean }) {
  if (collapsed) return <div className="mx-3 mb-2 mt-4 border-t border-background-700/70" />
  return (
    <p className="px-2 pb-2 pt-5 text-caption tracking-[0.08em] text-foreground-500">{children}</p>
  )
}

interface AccountMenuProps {
  collapsed: boolean
  onNavigate: () => void
  active: boolean
}

// 계정 줄: 이름을 누르면 위로 작은 메뉴가 열린다 (AI 도구 연결 · 화면 테마 · 로그아웃)
function AccountMenu({ collapsed, onNavigate, active }: AccountMenuProps) {
  const { user, memberLabel } = useCurrentUser()
  const logout = useLogout()
  const { theme, toggle: toggleTheme } = useTheme()
  const isLight = theme === 'light'
  const [open, setOpen] = useState(false)
  const rootRef = useRef<HTMLDivElement>(null)
  const triggerRef = useRef<HTMLButtonElement>(null)

  useEffect(() => {
    if (!open) return
    const onPointerDown = (e: PointerEvent) => {
      if (!rootRef.current?.contains(e.target as Node)) setOpen(false)
    }
    // 캡처 단계에서 먼저 받아 멈춘다: 모바일 서랍의 Esc 닫기(window)까지 번지지 않는다
    const onKeyDown = (e: KeyboardEvent) => {
      if (e.key !== 'Escape') return
      e.stopPropagation()
      setOpen(false)
      triggerRef.current?.focus()
    }
    document.addEventListener('pointerdown', onPointerDown)
    document.addEventListener('keydown', onKeyDown, true)
    return () => {
      document.removeEventListener('pointerdown', onPointerDown)
      document.removeEventListener('keydown', onKeyDown, true)
    }
  }, [open])

  const itemClass =
    'flex w-full cursor-pointer items-center gap-2.5 rounded-sm px-2.5 py-2.5 text-left text-body transition hover:bg-background-700/70 hover:text-foreground-50'

  return (
    <div ref={rootRef} className="relative">
      {open && (
        <div
          id="account-menu"
          className={`absolute z-40 rounded-md border border-background-600/70 bg-background-900/95 p-1 shadow-panel backdrop-blur-xl ${collapsed ? 'bottom-0 left-full ml-3 w-60' : 'bottom-full left-0 right-0 mb-2'}`}
        >
          {collapsed && (
            <div className="border-b border-background-700/70 px-2.5 pb-2 pt-1.5">
              <p className="truncate text-body text-foreground-100">{user.name}</p>
              <p className="truncate text-caption text-foreground-500">{memberLabel}</p>
            </div>
          )}
          <Link
            to="/connections"
            onClick={() => {
              setOpen(false)
              onNavigate()
            }}
            aria-current={active ? 'page' : undefined}
            className={`${itemClass} ${active ? 'text-primary-200' : 'text-foreground-200'}`}
          >
            <i aria-hidden className="ri-plug-2-line text-subtitle text-foreground-400" />
            <span className="flex-1">AI 도구 연결</span>
          </Link>
          <button
            type="button"
            role="switch"
            aria-checked={isLight}
            onClick={toggleTheme}
            className={`${itemClass} text-foreground-200`}
          >
            <i
              aria-hidden
              className={`${isLight ? 'ri-sun-line' : 'ri-moon-line'} text-subtitle text-foreground-400`}
            />
            <span className="flex-1">{isLight ? '라이트 모드' : '다크 모드'}</span>
            <span
              aria-hidden
              className={`relative h-5 w-9 shrink-0 rounded-full border transition ${isLight ? 'border-primary-500 bg-primary-500' : 'border-background-500 bg-background-700'}`}
            >
              <span
                className={`absolute top-0.5 h-3.5 w-3.5 rounded-full transition-all ${isLight ? 'left-[18px] bg-background-950' : 'left-0.5 bg-foreground-50'}`}
              />
            </span>
          </button>
          <div className="my-1 border-t border-background-700/70" />
          <button type="button" onClick={logout} className={`${itemClass} text-foreground-300`}>
            <i aria-hidden className="ri-logout-box-r-line text-subtitle text-foreground-400" />
            <span className="flex-1">로그아웃</span>
          </button>
        </div>
      )}

      <button
        ref={triggerRef}
        type="button"
        onClick={() => setOpen((v) => !v)}
        aria-expanded={open}
        aria-controls={open ? 'account-menu' : undefined}
        aria-label={collapsed ? `${user.name} 계정 메뉴` : undefined}
        title={collapsed ? `${user.name} · ${memberLabel}` : undefined}
        className={`flex w-full cursor-pointer items-center gap-2.5 rounded-md py-2 text-left transition hover:bg-background-800/70 ${collapsed ? 'justify-center px-0' : 'px-2'} ${open || active ? 'bg-background-800/70' : ''}`}
      >
        <span className="flex h-8 w-8 shrink-0 items-center justify-center rounded-full border border-primary-500/25 bg-primary-500/10 text-body font-medium text-primary-200">
          {user.name.slice(0, 1)}
        </span>
        {!collapsed && (
          <>
            <span className="min-w-0 flex-1">
              <span className="block truncate text-body text-foreground-100">{user.name}</span>
              <span className="block truncate text-caption text-foreground-500">{memberLabel}</span>
            </span>
            <i
              aria-hidden
              className={`ri-arrow-up-s-line text-subtitle text-foreground-500 transition ${open ? '' : 'rotate-180'}`}
            />
          </>
        )}
      </button>
    </div>
  )
}

function Sidebar({ onNavigate, collapsed = false, onToggleCollapse, onClose }: SidebarProps) {
  const navigate = useNavigate()
  const { user, project, projects, can } = useCurrentUser()
  const switchProject = useSwitchProject()
  const [projectMenuOpen, setProjectMenuOpen] = useState(false)
  const [switching, setSwitching] = useState(false)
  const [switchError, setSwitchError] = useState(false)
  const canCreateProject = PROJECT_CREATOR_LEVELS.includes(user.user_type)

  const { data: unread = [] } = useQuery(notificationQueries.unread())

  const unreadCount = unread.length
  const activeMenu = useActiveMenu()

  const govLinks = [
    { to: '/settings', label: '조직 관리', icon: 'ri-team-line', show: true },
    {
      to: '/admin',
      label: '회사 관리',
      icon: 'ri-building-line',
      show: user.user_type === 'ADMIN',
    },
    { to: '/audit', label: '감사 · 추론 로그', icon: 'ri-file-search-line', show: can.viewAudit },
  ].filter((item) => item.show)

  // 접힌 상태에서 프로젝트를 고르려면 먼저 펼친다 (목록에 이름이 필요하다)
  const onProjectButton = () => {
    if (collapsed) {
      onToggleCollapse?.()
      setProjectMenuOpen(true)
      return
    }
    setProjectMenuOpen((open) => !open)
  }

  const onSelectProject = async (projectId: number) => {
    setProjectMenuOpen(false)
    setSwitchError(false)
    setSwitching(true)
    try {
      await switchProject(projectId)
    } catch {
      setSwitchError(true)
      return
    } finally {
      setSwitching(false)
    }
    onNavigate()
    navigate('/dashboard')
  }

  return (
    <div className="flex h-full flex-col">
      {collapsed ? (
        // 접힌 상태: 로고 자리에 마우스를 올리면 펼치기 아이콘으로 바뀐다
        <div className="flex justify-center pb-5 pt-6">
          <button
            type="button"
            onClick={onToggleCollapse}
            aria-label={`사이드바 펼치기 (${TOGGLE_SHORTCUT})`}
            title={`사이드바 펼치기 (${TOGGLE_SHORTCUT})`}
            className="group relative flex h-9 w-9 cursor-pointer items-center justify-center rounded-md border border-primary-500/30 bg-primary-500/10 text-subtitle font-semibold text-primary-300 shadow-glow"
          >
            <span className="transition-opacity group-hover:opacity-0 group-focus-visible:opacity-0">
              H
            </span>
            <i
              aria-hidden
              className="ri-sidebar-unfold-line absolute text-subtitle opacity-0 transition-opacity group-hover:opacity-100 group-focus-visible:opacity-100"
            />
          </button>
        </div>
      ) : (
        <div className="flex items-center gap-2 pb-4 pl-5 pr-3 pt-5">
          <Link to="/dashboard" className="flex min-w-0 flex-1 cursor-pointer items-center gap-2.5">
            <span className="flex h-9 w-9 shrink-0 items-center justify-center rounded-md border border-primary-500/30 bg-primary-500/10 text-subtitle font-semibold text-primary-300 shadow-glow">
              H
            </span>
            <p className="truncate text-subtitle font-semibold tracking-[0.04em] text-foreground-50">
              HEADY
            </p>
          </Link>
          {onToggleCollapse && (
            <button
              type="button"
              onClick={onToggleCollapse}
              aria-label={`사이드바 접기 (${TOGGLE_SHORTCUT})`}
              title={`사이드바 접기 (${TOGGLE_SHORTCUT})`}
              className="flex h-8 w-8 shrink-0 cursor-pointer items-center justify-center rounded-md text-foreground-500 transition hover:bg-background-800/70 hover:text-foreground-100"
            >
              <i aria-hidden className="ri-sidebar-fold-line text-subtitle" />
            </button>
          )}
          {onClose && (
            <button
              type="button"
              onClick={onClose}
              aria-label="메뉴 닫기"
              className="flex h-11 w-11 shrink-0 cursor-pointer items-center justify-center rounded-md text-foreground-400 transition hover:bg-background-800/70 hover:text-foreground-100"
            >
              <i aria-hidden className="ri-close-line text-title" />
            </button>
          )}
        </div>
      )}

      <div className="px-3">
        <button
          type="button"
          onClick={onProjectButton}
          disabled={switching}
          aria-busy={switching}
          title={collapsed ? `${project.name} (프로젝트 바꾸기)` : undefined}
          aria-label={collapsed ? `${project.name} 프로젝트 바꾸기` : undefined}
          className={`flex w-full cursor-pointer items-center gap-2.5 rounded-md border border-background-600/70 bg-background-800/50 text-left transition hover:border-background-500 hover:bg-background-700/60 disabled:cursor-wait disabled:opacity-60 ${collapsed ? 'justify-center px-0 py-2' : 'px-3 py-2.5'}`}
        >
          <span className="flex h-7 w-7 shrink-0 items-center justify-center rounded-sm bg-secondary-700/70 text-caption font-semibold text-secondary-100">
            {project.name.slice(0, 2)}
          </span>
          {!collapsed && (
            <>
              <span className="min-w-0 flex-1">
                <span className="block truncate text-lead font-medium text-foreground-100">
                  {project.name}
                </span>
                <span className="block truncate text-small text-foreground-500">
                  {PROJECT_STATUS_LABEL[project.status]} · {formatDate(project.created_at)} 시작
                </span>
              </span>
              <i
                className={`ri-arrow-down-s-line text-sm text-foreground-500 transition ${projectMenuOpen ? 'rotate-180' : ''}`}
              />
            </>
          )}
        </button>

        {switchError && !collapsed && (
          <p role="alert" className="mt-1.5 px-1 text-caption text-red-300">
            프로젝트를 전환하지 못했습니다. 잠시 후 다시 시도해 주세요.
          </p>
        )}

        {projectMenuOpen && !collapsed && (
          <div className="mt-1.5 overflow-hidden rounded-md border border-background-600/70 bg-background-900/95 p-1 shadow-panel">
            {projects.map((item) => (
              <button
                key={item.project_id}
                type="button"
                onClick={() => void onSelectProject(item.project_id)}
                className={`flex w-full cursor-pointer items-center justify-between rounded-sm px-2.5 py-2 text-left text-body transition hover:bg-background-700/70 ${item.project_id === project.project_id ? 'text-primary-300' : 'text-foreground-300'}`}
              >
                <span className="truncate">{item.name}</span>
                {item.project_id === project.project_id && (
                  <i className="ri-check-line text-lead" />
                )}
              </button>
            ))}
            {canCreateProject && (
              <div className="mt-1 border-t border-background-700/80 pt-1">
                <button
                  type="button"
                  onClick={() => {
                    setProjectMenuOpen(false)
                    onNavigate()
                    navigate('/projects/new')
                  }}
                  className="flex w-full cursor-pointer items-center gap-2 rounded-sm px-2.5 py-2 text-body text-foreground-400 transition hover:bg-background-700/70 hover:text-foreground-100"
                >
                  <i className="ri-add-line text-lead" /> 새 프로젝트
                </button>
              </div>
            )}
          </div>
        )}
      </div>

      {!collapsed && (
        <div className="mt-2 px-3">
          <InvitationList onNavigate={onNavigate} />
        </div>
      )}

      <nav className="mt-4 flex-1 overflow-y-auto px-3" aria-label="주 메뉴">
        <ul className="space-y-0.5">
          {WORKSPACE_MENU.filter((item) => !item.pmOnly || can.viewOverview).map((item) => {
            const badge = item.to === '/notifications' && unreadCount > 0
            const isActive = activeMenu === item.to
            return (
              <li key={item.to}>
                <Link
                  to={item.to}
                  onClick={onNavigate}
                  title={collapsed ? item.label : undefined}
                  aria-label={collapsed ? item.label : undefined}
                  aria-current={isActive ? 'page' : undefined}
                  className={navItemClass(isActive, collapsed)}
                >
                  <>
                    <span
                      className={`flex h-5 w-5 items-center justify-center rounded-sm ${isActive ? 'text-primary-400' : 'text-foreground-500 group-hover:text-foreground-200'}`}
                    >
                      <i className={`${item.icon} text-subtitle`} />
                    </span>
                    {!collapsed && <span className="flex-1 whitespace-nowrap">{item.label}</span>}
                    {badge && !collapsed && (
                      <span className="flex h-4 min-w-4 items-center justify-center rounded-full bg-primary-500 px-1 text-caption font-semibold text-background-950">
                        {formatUnreadCount(unreadCount)}
                      </span>
                    )}
                    {badge && collapsed && (
                      <span
                        aria-hidden
                        className="absolute right-3 top-2 h-2 w-2 rounded-full bg-primary-500"
                      />
                    )}
                  </>
                </Link>
              </li>
            )
          })}
        </ul>

        <SectionLabel collapsed={collapsed}>관리</SectionLabel>
        <ul className="space-y-0.5">
          {govLinks.map((item) => (
            <li key={item.to}>
              <Link
                to={item.to}
                onClick={onNavigate}
                title={collapsed ? item.label : undefined}
                aria-label={collapsed ? item.label : undefined}
                aria-current={activeMenu === item.to ? 'page' : undefined}
                className={navItemClass(activeMenu === item.to, collapsed)}
              >
                <span className="flex h-5 w-5 items-center justify-center">
                  <i className={`${item.icon} text-subtitle`} />
                </span>
                {!collapsed && <span className="flex-1 whitespace-nowrap">{item.label}</span>}
              </Link>
            </li>
          ))}
        </ul>
      </nav>

      <div className="border-t border-background-700/70 px-3 py-3">
        <AccountMenu
          collapsed={collapsed}
          onNavigate={onNavigate}
          active={activeMenu === '/connections'}
        />
      </div>
    </div>
  )
}

export default Sidebar
