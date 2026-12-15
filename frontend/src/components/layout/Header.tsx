import { useQuery } from '@tanstack/react-query'
import { useEffect, useMemo, useRef, useState } from 'react'
import { Link, useLocation } from 'react-router'

import { documentPath, documentQueries } from '../../api/documents'
import { formatUnreadCount, notificationQueries } from '../../api/notifications'
import { useCurrentUser } from '../../hooks/useAuth'

const PAGE_TITLES: Record<string, string> = {
  '/dashboard': '대시보드',
  '/documents': '기준 문서',
  '/notifications': '변경 알림',
  '/submit': '변경 제출',
  '/assistant': 'AI 어시스턴트',
  '/overview': '전체 현황',
  '/settings': '조직 관리',
  '/admin': '회사 관리',
  '/audit': '감사 · 추론 로그',
}

const SEARCH_LIMIT = 5
const IS_MAC = typeof navigator !== 'undefined' && /Mac|iPhone|iPad/.test(navigator.platform)
const SEARCH_SHORTCUT = IS_MAC ? '⌘K' : 'Ctrl K'

interface HeaderProps {
  onOpenMenu: () => void
}

function Header({ onOpenMenu }: HeaderProps) {
  const { pathname } = useLocation()
  const { project } = useCurrentUser()
  const [keyword, setKeyword] = useState('')
  const [alertsOpen, setAlertsOpen] = useState(false)
  const searchRef = useRef<HTMLInputElement>(null)

  // ⌘K / Ctrl+K 로 어느 화면에서든 문서 검색창으로 간다
  useEffect(() => {
    const onKeyDown = (e: KeyboardEvent) => {
      if ((e.metaKey || e.ctrlKey) && e.key.toLowerCase() === 'k') {
        e.preventDefault()
        searchRef.current?.focus()
        searchRef.current?.select()
      }
    }
    window.addEventListener('keydown', onKeyDown)
    return () => window.removeEventListener('keydown', onKeyDown)
  }, [])

  const { data: documents = [] } = useQuery(documentQueries.list(project.project_id))
  const { data: unread = [] } = useQuery(notificationQueries.unread())

  const title =
    pathname.startsWith('/documents/') || pathname.startsWith('/versions/')
      ? '변경사항 비교'
      : (PAGE_TITLES[pathname] ?? '프로젝트')

  const searchResults = useMemo(() => {
    const q = keyword.trim()
    if (!q) return []
    return documents
      .filter((d) => d.name.includes(q) || d.summary.includes(q) || d.team.includes(q))
      .slice(0, SEARCH_LIMIT)
  }, [documents, keyword])

  return (
    <header className="sticky top-0 z-20 border-b border-background-700/60 bg-background-950/85 backdrop-blur-xl">
      <div className="flex h-16 items-center gap-3 px-4 md:px-8">
        <button
          type="button"
          onClick={onOpenMenu}
          aria-label="메뉴 열기"
          className="flex h-9 w-9 cursor-pointer items-center justify-center rounded-md border border-background-600/70 text-foreground-200 lg:hidden"
        >
          <i className="ri-menu-line text-lg" />
        </button>

        <div className="hidden items-center gap-2 md:flex">
          <span className="text-small uppercase tracking-[0.16em] text-foreground-500">
            {project.name}
          </span>
          <i className="ri-arrow-right-s-line text-foreground-600" />
          <span className="text-lead text-foreground-200">{title}</span>
          <span className="ml-2 inline-flex items-center gap-1.5 rounded-full border border-accent-500/25 bg-accent-500/10 px-2 py-0.5 text-caption uppercase tracking-wider text-accent-400">
            <span className="h-1.5 w-1.5 rounded-full bg-accent-400" /> live
          </span>
        </div>

        <div className="relative ml-auto hidden w-[300px] md:block">
          <span className="pointer-events-none absolute left-3 top-1/2 flex h-4 w-4 -translate-y-1/2 items-center justify-center text-foreground-500">
            <i className="ri-search-line text-subtitle" />
          </span>
          <input
            value={keyword}
            ref={searchRef}
            onChange={(e) => setKeyword(e.target.value)}
            onKeyDown={(e) => {
              if (e.key === 'Escape') {
                setKeyword('')
                e.currentTarget.blur()
              }
            }}
            aria-label={`문서·팀 검색 (${SEARCH_SHORTCUT})`}
            placeholder="문서·팀 검색"
            className="h-9 w-full rounded-md border border-background-600/70 bg-background-800/60 pl-9 pr-14 text-body text-foreground-100 outline-none transition placeholder:text-foreground-600 focus:border-primary-500/60 focus:bg-background-800"
          />
          <span className="pointer-events-none absolute right-2.5 top-1/2 -translate-y-1/2 rounded-sm border border-background-500/70 px-1.5 py-0.5 text-caption text-foreground-500">
            {SEARCH_SHORTCUT}
          </span>
          {keyword.trim() && (
            <div className="absolute left-0 top-11 w-full overflow-hidden rounded-md border border-background-600/70 p-1 shadow-panel backdrop-blur-xl">
              {searchResults.length === 0 ? (
                <p className="px-3 py-3 text-body text-foreground-500">검색 결과가 없습니다.</p>
              ) : (
                searchResults.map((doc) => (
                  <Link
                    key={doc.id}
                    to={documentPath(doc)}
                    onClick={() => setKeyword('')}
                    className="flex cursor-pointer items-center gap-2 rounded-sm px-2.5 py-2 transition hover:bg-background-700/70"
                  >
                    <i className="ri-file-text-line text-lead text-foreground-500" />
                    <span className="min-w-0 flex-1 truncate text-body text-foreground-200">
                      {doc.name}
                    </span>
                    <span className="text-caption text-foreground-500">
                      v{doc.version}
                    </span>
                  </Link>
                ))
              )}
            </div>
          )}
        </div>

        <div className="relative ml-auto md:ml-0">
          <button
            type="button"
            onClick={() => setAlertsOpen((open) => !open)}
            aria-label="알림"
            className="relative flex h-9 w-9 cursor-pointer items-center justify-center rounded-md border border-background-600/70 text-foreground-300 transition hover:border-background-500 hover:text-foreground-50"
          >
            <i className="ri-notification-3-line text-subtitle" />
            {unread.length > 0 && (
              <span className="absolute -right-1 -top-1 flex h-4 min-w-4 items-center justify-center rounded-full border border-background-950 bg-red-500 px-1 text-caption font-semibold text-white">
                {formatUnreadCount(unread.length)}
              </span>
            )}
          </button>

          {alertsOpen && (
            <div className="absolute right-0 top-11 w-[320px] overflow-hidden rounded-md border border-background-600/70 shadow-panel backdrop-blur-xl">
              <div className="flex items-center justify-between border-b border-background-700/80 px-3.5 py-2.5">
                <p className="text-small uppercase tracking-[0.16em] text-foreground-400">
                  미확인 알림
                </p>
                <Link
                  to="/notifications"
                  onClick={() => setAlertsOpen(false)}
                  className="cursor-pointer text-small text-primary-300 hover:text-primary-200"
                >
                  전체 보기
                </Link>
              </div>
              <ul>
                {unread.map((n) => (
                  <li key={n.id}>
                    <Link
                      to={n.href}
                      onClick={() => setAlertsOpen(false)}
                      className="flex cursor-pointer gap-2.5 border-b border-background-800/80 px-3.5 py-3 transition last:border-0 hover:bg-background-800/70"
                    >
                      <span className="mt-1.5 h-1.5 w-1.5 shrink-0 rounded-full bg-red-400" />
                      <span className="min-w-0">
                        <span className="block truncate text-body text-foreground-100">
                          {n.title}
                        </span>
                        <span className="mt-0.5 block truncate text-small text-foreground-500">
                          {n.summary[0] ?? ''} · {n.time}
                        </span>
                      </span>
                    </Link>
                  </li>
                ))}
              </ul>
            </div>
          )}
        </div>

        <Link
          to="/submit"
          className="hidden h-9 cursor-pointer items-center gap-1.5 whitespace-nowrap rounded-md bg-foreground-50 px-3.5 text-body font-medium text-background-950 transition hover:bg-foreground-100 sm:flex"
        >
          <i className="ri-upload-cloud-2-line text-subtitle" /> 변경 제출
        </Link>
      </div>
    </header>
  )
}

export default Header
