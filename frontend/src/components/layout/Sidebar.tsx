import { useQuery } from '@tanstack/react-query'
import { useState } from 'react'
import { Link, NavLink, useNavigate } from 'react-router'

import { formatUnreadCount, notificationQueries } from '../../api/notifications'
import { PROJECT_CREATOR_LEVELS } from '../../api/organizations'
import { formatDate, PROJECT_STATUS_LABEL } from '../../api/project'
import { useCurrentUser, useLogout, useSelectProject } from '../../hooks/useAuth'
import { useTheme } from '../../hooks/useTheme'
import InvitationList from '../InvitationList'

const WORKSPACE_MENU = [
  { to: '/dashboard', label: '대시보드', icon: 'ri-dashboard-line', end: true },
  { to: '/overview', label: '전체 현황', icon: 'ri-bar-chart-box-line', pmOnly: true },
  { to: '/documents', label: '기준 문서', icon: 'ri-file-shield-2-line' },
  { to: '/notifications', label: '변경 알림', icon: 'ri-notification-3-line' },
  { to: '/submit', label: '변경 제출', icon: 'ri-upload-cloud-2-line' },
  { to: '/assistant', label: 'AI 어시스턴트', icon: 'ri-sparkling-2-line' },
]

const GOVERN_MENU = [
  { label: '기준선', icon: 'ri-anchor-line' },
  { label: 'MCP 연동', icon: 'ri-plug-2-line' },
]

interface SidebarProps {
  onNavigate: () => void
}

function Sidebar({ onNavigate }: SidebarProps) {
  const navigate = useNavigate()
  const { user, project, projects, teamName, roleLabel, can } = useCurrentUser()
  const logout = useLogout()
  const selectProject = useSelectProject()
  const [projectMenuOpen, setProjectMenuOpen] = useState(false)
  const canCreateProject = PROJECT_CREATOR_LEVELS.includes(user.user_type)
  const { theme, toggle: toggleTheme } = useTheme()
  const isLight = theme === 'light'

  const { data: unread = [] } = useQuery(notificationQueries.unread())

  const unreadCount = unread.length


  return (
    <div className="flex h-full flex-col">
      <Link to="/" className="flex cursor-pointer items-center gap-2.5 px-5 pb-5 pt-6">
        <span className="flex h-9 w-9 items-center justify-center rounded-md border border-primary-500/30 bg-primary-500/10 text-subtitle font-semibold text-primary-300 shadow-glow">
          헤
        </span>
        <div className="min-w-0">
          <p className="truncate text-subtitle font-semibold text-foreground-50">헤디</p>
          <p className="text-caption uppercase tracking-[0.18em] text-foreground-500">
            hedy workspace
          </p>
        </div>
      </Link>

      <div className="px-3">
        <button
          type="button"
          onClick={() => setProjectMenuOpen((open) => !open)}
          className="flex w-full cursor-pointer items-center gap-2.5 rounded-md border border-background-600/70 bg-background-800/50 px-3 py-2.5 text-left transition hover:border-background-500 hover:bg-background-700/60"
        >
          <span className="flex h-7 w-7 items-center justify-center rounded-sm bg-secondary-700/70 text-caption font-semibold text-secondary-100">
            {project.name.slice(0, 2)}
          </span>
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
        </button>

        {projectMenuOpen && (
          <div className="mt-1.5 overflow-hidden rounded-md border border-background-600/70 bg-background-900/95 p-1 shadow-panel">
            {projects.map((item) => (
              <button
                key={item.project_id}
                type="button"
                onClick={() => {
                  setProjectMenuOpen(false)
                  selectProject(item.project_id)
                  navigate('/dashboard')
                }}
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

      <div className="mt-2 px-3">
        <InvitationList onNavigate={onNavigate} />
      </div>

      <nav className="mt-6 flex-1 overflow-y-auto px-3">
        <p className="px-2 pb-2 text-caption uppercase tracking-[0.2em] text-foreground-600">
          Workspace
        </p>
        <ul className="space-y-0.5">
          {WORKSPACE_MENU.filter((item) => !item.pmOnly || can.viewOverview).map((item) => (
            <li key={item.to}>
              <NavLink
                to={item.to}
                end={item.end}
                onClick={onNavigate}
                className={({ isActive }) =>
                  `group flex cursor-pointer items-center gap-2.5 rounded-md px-2.5 py-2.5 text-lead transition ${isActive ? 'bg-primary-500/10 text-primary-200' : 'text-foreground-300 hover:bg-background-800/70 hover:text-foreground-100'}`
                }
              >
                {({ isActive }) => (
                  <>
                    <span
                      className={`flex h-5 w-5 items-center justify-center rounded-sm ${isActive ? 'text-primary-400' : 'text-foreground-500 group-hover:text-foreground-200'}`}
                    >
                      <i className={`${item.icon} text-subtitle`} />
                    </span>
                    <span className="flex-1 whitespace-nowrap">{item.label}</span>
                    {item.to === '/notifications' && unreadCount > 0 && (
                      <span className="flex h-4 min-w-4 items-center justify-center rounded-full bg-primary-500 px-1 text-caption font-semibold text-background-950">
                        {formatUnreadCount(unreadCount)}
                      </span>
                    )}
                  </>
                )}
              </NavLink>
            </li>
          ))}
        </ul>

        <p className="px-2 pb-2 pt-6 text-caption uppercase tracking-[0.2em] text-foreground-600">
          Govern
        </p>
        <ul className="space-y-0.5">
          <li>
            <NavLink
              to="/settings"
              onClick={onNavigate}
              className={({ isActive }) =>
                `flex cursor-pointer items-center gap-2.5 rounded-md px-2.5 py-2.5 text-lead transition ${isActive ? 'bg-primary-500/10 text-primary-200' : 'text-foreground-300 hover:bg-background-800/70 hover:text-foreground-100'}`
              }
            >
              <span className="flex h-5 w-5 items-center justify-center">
                <i className="ri-team-line text-subtitle" />
              </span>
              <span className="flex-1 whitespace-nowrap">조직 관리</span>
            </NavLink>
          </li>
          {user.user_type === 'ADMIN' && (
            <li>
              <NavLink
                to="/admin"
                onClick={onNavigate}
                className={({ isActive }) =>
                  `flex cursor-pointer items-center gap-2.5 rounded-md px-2.5 py-2.5 text-lead transition ${isActive ? 'bg-primary-500/10 text-primary-200' : 'text-foreground-300 hover:bg-background-800/70 hover:text-foreground-100'}`
                }
              >
                <span className="flex h-5 w-5 items-center justify-center">
                  <i className="ri-building-line text-subtitle" />
                </span>
                <span className="flex-1 whitespace-nowrap">회사 관리</span>
              </NavLink>
            </li>
          )}
          {can.viewAudit && (
            <li>
              <NavLink
                to="/audit"
                onClick={onNavigate}
                className={({ isActive }) =>
                  `flex cursor-pointer items-center gap-2.5 rounded-md px-2.5 py-2.5 text-lead transition ${isActive ? 'bg-primary-500/10 text-primary-200' : 'text-foreground-300 hover:bg-background-800/70 hover:text-foreground-100'}`
                }
              >
                <span className="flex h-5 w-5 items-center justify-center">
                  <i className="ri-file-search-line text-subtitle" />
                </span>
                <span className="flex-1 whitespace-nowrap">감사 · 추론 로그</span>
              </NavLink>
            </li>
          )}
          {GOVERN_MENU.map((item) => (
            <li key={item.label}>
              <button
                type="button"
                disabled
                aria-disabled="true"
                title="준비 중인 기능입니다"
                className="flex w-full cursor-not-allowed items-center gap-2.5 rounded-md px-2.5 py-2.5 text-lead text-foreground-600"
              >
                <span className="flex h-5 w-5 items-center justify-center">
                  <i className={`${item.icon} text-subtitle`} />
                </span>
                <span className="flex-1 whitespace-nowrap text-left">{item.label}</span>
                <span className="text-caption uppercase tracking-wider text-foreground-600">
                  soon
                </span>
              </button>
            </li>
          ))}
        </ul>
      </nav>

      <div className="border-t border-background-700/70 px-3 py-3">
        <button
          type="button"
          role="switch"
          aria-checked={isLight}
          onClick={toggleTheme}
          className="mb-2 flex w-full cursor-pointer items-center gap-2.5 rounded-md px-2.5 py-2 text-lead text-foreground-300 transition hover:bg-background-800/70 hover:text-foreground-100"
        >
          <span className="flex h-5 w-5 items-center justify-center">
            <i className={`${isLight ? 'ri-sun-line' : 'ri-moon-line'} text-subtitle`} aria-hidden />
          </span>
          <span className="flex-1 text-left">{isLight ? '라이트 모드' : '다크 모드'}</span>
          <span
            className={`relative h-5 w-9 shrink-0 rounded-full border transition ${isLight ? 'border-primary-500 bg-primary-500' : 'border-background-500 bg-background-700'}`}
            aria-hidden
          >
            <span
              className={`absolute top-0.5 h-3.5 w-3.5 rounded-full transition-all ${isLight ? 'left-[18px] bg-background-950' : 'left-0.5 bg-foreground-50'}`}
            />
          </span>
        </button>
        <div className="flex items-center gap-2.5 rounded-md px-2 py-1.5">
          <span className="flex h-8 w-8 items-center justify-center rounded-full border border-primary-500/25 bg-primary-500/10 text-body font-medium text-primary-200">
            {user.name.slice(0, 1)}
          </span>
          <div className="min-w-0 flex-1">
            <p className="truncate text-body text-foreground-100">{user.name}</p>
            <p className="truncate text-caption text-foreground-500">
              {teamName} · {roleLabel}
            </p>
          </div>
          <button
            type="button"
            onClick={logout}
            aria-label="로그아웃"
            className="flex h-7 w-7 cursor-pointer items-center justify-center rounded-sm text-foreground-500 transition hover:bg-background-700/70 hover:text-foreground-100"
          >
            <i className="ri-logout-box-r-line text-subtitle" />
          </button>
        </div>
      </div>

    </div>
  )
}

export default Sidebar
