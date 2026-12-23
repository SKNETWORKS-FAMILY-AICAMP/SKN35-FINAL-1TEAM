import { useQuery } from '@tanstack/react-query'
import { useCallback, useEffect, useMemo, useRef, useState, type KeyboardEvent as ReactKeyboardEvent } from 'react'
import { Link, useLocation, useNavigate } from 'react-router'

import { documentPath, documentQueries } from '../../api/documents'
import { formatUnreadCount, notificationQueries } from '../../api/notifications'
import { useCurrentUser } from '../../hooks/useAuth'
import NotificationDrawer from '../NotificationDrawer'

const PAGE_TITLES: Record<string, string> = {
  '/dashboard': '대시보드',
  '/documents': 'HEAD 문서',
  '/notifications': '변경 알림',
  '/submit': '문서 업로드',
  '/assistant': 'AI 어시스턴트',
  '/connections': 'AI 도구 연결',
  '/overview': '전체 현황',
  '/settings': '조직 관리',
  '/admin': '회사 관리',
  '/audit': '감사 · 추론 로그',
}

const SEARCH_LIMIT = 5
const RESULTS_ID = 'header-search-results'
const IS_MAC = typeof navigator !== 'undefined' && /Mac|iPhone|iPad/.test(navigator.platform)
const SEARCH_SHORTCUT = IS_MAC ? '⌘K' : 'Ctrl K'

interface SearchResult {
  key: string
  to: string
  icon: string
  label: string
  note: string
}

interface HeaderProps {
  onOpenMenu: () => void
}

function Header({ onOpenMenu }: HeaderProps) {
  const { pathname } = useLocation()
  const navigate = useNavigate()
  const { project, teams } = useCurrentUser()
  const [keyword, setKeyword] = useState('')
  const [searchOpen, setSearchOpen] = useState(false)
  const [activeIndex, setActiveIndex] = useState(-1)
  const [alertsOpen, setAlertsOpen] = useState(false)
  const searchRef = useRef<HTMLInputElement>(null)
  const closeAlerts = useCallback(() => setAlertsOpen(false), [])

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

  // 팀이 먼저 나온다. 문서가 없는 팀도 이름·키워드로 찾는다 (누르면 조직 관리의 그 팀)
  const searchResults = useMemo<SearchResult[]>(() => {
    const q = keyword.trim().toLowerCase()
    if (!q) return []
    const has = (text: string) => text.toLowerCase().includes(q)
    return [
      ...teams
        .filter((t) => has(t.name) || t.keywords.some(has))
        .slice(0, SEARCH_LIMIT)
        .map((t) => ({
          key: `team-${t.project_team_id}`,
          to: `/settings?team=${t.project_team_id}`,
          icon: 'ri-team-line',
          label: t.name,
          note: `팀 · ${t.member_count}명`,
        })),
      ...documents
        .filter((d) => has(d.name) || has(d.summary) || has(d.team))
        .slice(0, SEARCH_LIMIT)
        .map((d) => ({
          key: `doc-${d.id}`,
          to: documentPath(d),
          icon: 'ri-file-text-line',
          label: d.name,
          note: `v${d.version}`,
        })),
    ]
  }, [documents, teams, keyword])
  const showResults = searchOpen && keyword.trim() !== ''

  const closeSearch = () => {
    setKeyword('')
    setSearchOpen(false)
    setActiveIndex(-1)
  }

  const handleSearchKey = (e: ReactKeyboardEvent<HTMLInputElement>) => {
    // 한글 조합 중의 Enter·방향키는 글자 입력에 쓰인다
    if (e.nativeEvent.isComposing) return
    if (e.key === 'Escape') {
      closeSearch()
      e.currentTarget.blur()
      return
    }
    const count = searchResults.length
    if (count === 0) return
    if (e.key === 'ArrowDown' || e.key === 'ArrowUp') {
      e.preventDefault()
      setSearchOpen(true)
      setActiveIndex((i) =>
        e.key === 'ArrowDown' ? (i + 1) % count : i <= 0 ? count - 1 : i - 1,
      )
    } else if (e.key === 'Enter' && showResults) {
      e.preventDefault()
      navigate(searchResults[Math.max(activeIndex, 0)].to)
      closeSearch()
      e.currentTarget.blur()
    }
  }

  return (
    <header className="sticky top-0 z-20 border-b border-background-700/60 bg-background-950/90 backdrop-blur-xl">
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
          <span className="max-w-[200px] truncate text-body text-foreground-500">
            {project.name}
          </span>
          <i className="ri-arrow-right-s-line text-foreground-600" />
          <span className="text-body font-medium text-foreground-100">{title}</span>
        </div>

        <div className="relative ml-auto hidden w-[300px] md:block">
          <span className="pointer-events-none absolute left-3 top-1/2 flex h-4 w-4 -translate-y-1/2 items-center justify-center text-foreground-500">
            <i className="ri-search-line text-subtitle" />
          </span>
          <input
            value={keyword}
            ref={searchRef}
            onChange={(e) => {
              setKeyword(e.target.value)
              setSearchOpen(true)
              setActiveIndex(-1)
            }}
            onFocus={() => setSearchOpen(true)}
            onBlur={() => setSearchOpen(false)}
            onKeyDown={handleSearchKey}
            role="combobox"
            aria-autocomplete="list"
            aria-expanded={showResults}
            aria-controls={RESULTS_ID}
            aria-activedescendant={
              showResults && activeIndex >= 0 ? `${RESULTS_ID}-${activeIndex}` : undefined
            }
            aria-label={`문서·팀 검색 (${SEARCH_SHORTCUT})`}
            placeholder="문서·팀 검색"
            className="h-9 w-full rounded-md border border-background-600/70 bg-background-800/60 pl-9 pr-14 text-body text-foreground-100 outline-none transition placeholder:text-foreground-600 focus:border-primary-500/60 focus:bg-background-800"
          />
          <span className="pointer-events-none absolute right-2.5 top-1/2 -translate-y-1/2 rounded-sm border border-background-500/70 px-1.5 py-0.5 text-caption text-foreground-500">
            {SEARCH_SHORTCUT}
          </span>
          {showResults && (
            // 결과를 누를 때 입력창 포커스가 먼저 빠져 목록이 닫히지 않게 한다
            <div
              id={RESULTS_ID}
              role="listbox"
              aria-label="검색 결과"
              onMouseDown={(e) => e.preventDefault()}
              className="layer absolute left-0 top-11 w-full overflow-hidden rounded-md p-1"
            >
              {searchResults.length === 0 ? (
                <p className="px-3 py-3 text-body text-foreground-500">검색 결과가 없습니다.</p>
              ) : (
                searchResults.map((result, index) => (
                  <Link
                    key={result.key}
                    id={`${RESULTS_ID}-${index}`}
                    role="option"
                    aria-selected={index === activeIndex}
                    tabIndex={-1}
                    to={result.to}
                    onClick={() => {
                      closeSearch()
                      searchRef.current?.blur()
                    }}
                    onMouseEnter={() => setActiveIndex(index)}
                    className={`flex cursor-pointer items-center gap-2 rounded-sm px-2.5 py-2 transition ${index === activeIndex ? 'bg-background-700/70' : ''}`}
                  >
                    <i className={`${result.icon} text-lead text-foreground-500`} />
                    <span className="min-w-0 flex-1 truncate text-body text-foreground-200">
                      {result.label}
                    </span>
                    <span className="shrink-0 text-caption text-foreground-500">{result.note}</span>
                  </Link>
                ))
              )}
            </div>
          )}
        </div>

        <div className="relative ml-auto md:ml-0">
          <button
            type="button"
            onClick={() => setAlertsOpen(true)}
            aria-label={unread.length > 0 ? `알림 ${unread.length}건` : '알림'}
            aria-haspopup="dialog"
            className="relative flex h-9 w-9 cursor-pointer items-center justify-center rounded-md border border-background-600/70 text-foreground-300 transition hover:border-background-500 hover:text-foreground-50"
          >
            <i className="ri-notification-3-line text-subtitle" />
            {unread.length > 0 && (
              <span className="absolute -right-1 -top-1 flex h-4 min-w-4 items-center justify-center rounded-full border border-background-950 bg-red-500 px-1 text-caption font-semibold text-white">
                {formatUnreadCount(unread.length)}
              </span>
            )}
          </button>

          {alertsOpen && <NotificationDrawer onClose={closeAlerts} />}
        </div>
      </div>
    </header>
  )
}

export default Header
