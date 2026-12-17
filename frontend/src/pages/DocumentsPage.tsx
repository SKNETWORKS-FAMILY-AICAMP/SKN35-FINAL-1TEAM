import { useQuery } from '@tanstack/react-query'
import { useMemo, useState } from 'react'
import { Link } from 'react-router'

import {
  documentPath,
  documentQueries,
  SCOPE_DESC,
  type DocumentSummary,
  type FileExt,
  type Scope,
} from '../api/documents'
import Badge, { type BadgeTone } from '../components/Badge'
import DocumentHistoryDrawer from '../components/DocumentHistoryDrawer'
import Page from '../components/Page'
import { QueryError, SkeletonRows } from '../components/QueryState'
import SelectBox from '../components/SelectBox'
import { useCurrentUser } from '../hooks/useAuth'

const ALL_TEAMS = '전체'

const SCOPE_TONE: Record<Scope, BadgeTone> = {
  '사내 공개': 'primary',
  '프로젝트 내부': 'neutral',
  '팀 내부': 'warning',
  '외부 공유': 'accent',
}

const EXT_ICON: Partial<Record<FileExt, string>> = {
  PPTX: 'ri-slideshow-line',
  XLSX: 'ri-table-line',
  DOCX: 'ri-file-word-2-line',
}

function DocumentsPage() {
  const { project, teams } = useCurrentUser()
  const [team, setTeam] = useState(ALL_TEAMS)
  const [keyword, setKeyword] = useState('')
  const [pendingOnly, setPendingOnly] = useState(false)
  const [historyDoc, setHistoryDoc] = useState<DocumentSummary | null>(null)

  const {
    data: documents = [],
    isLoading,
    isError,
    refetch,
  } = useQuery(documentQueries.list(project.project_id))

  const teamFilters = [ALL_TEAMS, ...teams.flatMap((t) => (t.name ? [t.name] : []))]

  const filtered = useMemo(() => {
    const q = keyword.trim()
    return documents.filter(
      (doc) =>
        (team === ALL_TEAMS || doc.team === team) &&
        (!q || doc.name.includes(q) || doc.summary.includes(q)) &&
        (!pendingOnly || doc.pending),
    )
  }, [documents, team, keyword, pendingOnly])

  const resetFilters = () => {
    setTeam(ALL_TEAMS)
    setKeyword('')
    setPendingOnly(false)
  }

  return (
    <Page
      title="HEAD 문서"
      meta="팀이 지금 따르는 승인된 최신본입니다. 승인되면 새 버전이 HEAD가 됩니다."
    >
      {/* 팀은 늘어날 수 있어 탭 대신 선택 상자로 거른다. 한 줄: 검색 · 팀 · 승인 대기 · 건수 */}
      <section className="flex flex-col gap-3 md:flex-row md:items-center">
        <div className="relative md:w-[320px]">
          <span className="pointer-events-none absolute left-3 top-1/2 flex h-4 w-4 -translate-y-1/2 items-center justify-center text-foreground-500">
            <i className="ri-search-line text-lead" />
          </span>
          <input
            value={keyword}
            onChange={(e) => setKeyword(e.target.value)}
            placeholder="문서명 또는 요약 검색"
            aria-label="문서 검색"
            className="h-10 w-full rounded-md border border-background-600/70 bg-background-800/50 pl-9 pr-3 text-body text-foreground-100 outline-none transition placeholder:text-foreground-600 focus:border-primary-500/60"
          />
        </div>
        <div className="flex items-center gap-2">
          <SelectBox
            value={team}
            onChange={(e) => setTeam(e.target.value)}
            aria-label="팀"
            wrapperClassName="block w-[180px]"
          >
            {teamFilters.map((name) => (
              <option key={name} value={name}>
                {name === ALL_TEAMS ? '모든 팀' : name}
              </option>
            ))}
          </SelectBox>
          <button
            type="button"
            onClick={() => setPendingOnly((v) => !v)}
            aria-pressed={pendingOnly}
            className={`flex h-10 cursor-pointer items-center gap-1.5 whitespace-nowrap rounded-md border px-3 text-small transition ${pendingOnly ? 'border-primary-500/50 bg-primary-500/10 text-primary-200' : 'border-background-600/70 text-foreground-400 hover:text-foreground-100'}`}
          >
            <i
              className={`text-lead ${pendingOnly ? 'ri-checkbox-line' : 'ri-checkbox-blank-line'}`}
            />
            승인 대기만
          </button>
        </div>
        <span className="text-small text-foreground-500 md:ml-auto">
          {filtered.length === documents.length
            ? `${documents.length}건`
            : `${filtered.length} / ${documents.length}건`}
        </span>
      </section>

      {isLoading && <SkeletonRows rows={5} />}
      {isError && (
        <QueryError message="HEAD 문서를 불러오지 못했습니다." onRetry={() => refetch()} />
      )}

      {!isLoading && !isError && (
        // 문서는 이름·버전·공개 범위·반영일을 줄 맞춰 비교해야 해서 카드 격자 대신 목록 하나로 보여 준다
        <section className="panel overflow-hidden">
          <div className="hidden grid-cols-[minmax(0,1fr)_96px_120px_150px_88px] gap-4 border-b border-background-700/60 py-2.5 pl-5 pr-[68px] text-caption text-foreground-500 lg:grid">
            <span>문서</span>
            <span>버전</span>
            <span>공개 범위</span>
            <span>최근 반영</span>
            <span className="text-right">변경</span>
          </div>

          {filtered.length === 0 ? (
            <div className="flex flex-col items-center justify-center gap-2 py-16 text-center">
              <i className="ri-file-search-line text-heading text-foreground-500" />
              <p className="text-body text-foreground-300">조건에 맞는 문서가 없습니다.</p>
              <button
                type="button"
                onClick={resetFilters}
                className="cursor-pointer text-small text-primary-300 hover:text-primary-200"
              >
                필터 초기화
              </button>
            </div>
          ) : (
            <ul className="divide-y divide-background-800/80">
              {filtered.map((doc) => (
                <li key={doc.id} className="flex items-stretch">
                  <Link
                    to={documentPath(doc)}
                    className="group grid min-w-0 flex-1 cursor-pointer grid-cols-1 gap-2 px-5 py-3.5 transition hover:bg-background-800/50 lg:grid-cols-[minmax(0,1fr)_96px_120px_150px_88px] lg:items-center lg:gap-4"
                  >
                    <span className="flex min-w-0 items-center gap-3">
                      <span className="flex h-9 w-9 shrink-0 items-center justify-center rounded-sm bg-background-800/80 text-lead text-foreground-400">
                        <i className={EXT_ICON[doc.ext] ?? 'ri-markdown-line'} />
                      </span>
                      <span className="min-w-0">
                        <span className="flex items-center gap-2">
                          <span className="truncate text-body font-medium text-foreground-100 transition group-hover:text-primary-200">
                            {doc.name}
                          </span>
                          {doc.pending && (
                            <Badge tone="warning" dot className="shrink-0">
                              v{doc.version + 1} 검토 중
                            </Badge>
                          )}
                        </span>
                        <span className="mt-0.5 block truncate text-small text-foreground-500">
                          {doc.team} · {doc.owner}
                          {doc.summary && ` · ${doc.summary}`}
                        </span>
                      </span>
                    </span>
                    <span className="flex flex-wrap items-center gap-2 lg:contents">
                      <span className="text-small text-primary-300">HEAD v{doc.version}</span>
                      <span title={SCOPE_DESC[doc.scope]}>
                        <Badge tone={SCOPE_TONE[doc.scope]}>{doc.scope}</Badge>
                      </span>
                      <span className="text-small text-foreground-500">
                        {doc.updatedAt} · {doc.size}
                      </span>
                      <span className="text-small text-foreground-400 lg:text-right">
                        <span className="lg:hidden">변경 </span>
                        {doc.changes}건
                      </span>
                    </span>
                  </Link>
                  <div className="flex w-12 shrink-0 items-start justify-center pt-3.5 lg:items-center lg:pt-0">
                    <button
                      type="button"
                      onClick={() => setHistoryDoc(doc)}
                      aria-label={`${doc.name} 이력 보기`}
                      title="이력 보기"
                      className="flex h-8 w-8 cursor-pointer items-center justify-center rounded-sm text-foreground-500 transition hover:bg-background-800 hover:text-foreground-100"
                    >
                      <i className="ri-history-line text-lead" />
                    </button>
                  </div>
                </li>
              ))}
            </ul>
          )}
        </section>
      )}
      {historyDoc && (
        <DocumentHistoryDrawer
          documentId={historyDoc.documentId}
          documentName={historyDoc.name}
          onClose={() => setHistoryDoc(null)}
        />
      )}
    </Page>
  )
}

export default DocumentsPage
