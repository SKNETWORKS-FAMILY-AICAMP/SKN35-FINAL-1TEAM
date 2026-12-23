import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query'
import { useMemo, useState } from 'react'
import { Link, useLocation, useNavigationType, useSearchParams } from 'react-router'

import { errorMessage } from '../api/client'
import {
  deleteDocument,
  documentPath,
  documentQueries,
  SCOPE_DESC,
  type DocumentSummary,
  type FileExt,
  type Scope,
} from '../api/documents'
import { projectQueries } from '../api/project'
import Badge, { type BadgeTone } from '../components/Badge'
import ConfirmDialog from '../components/ConfirmDialog'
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
  const { project, teams, isPM, isPL } = useCurrentUser()
  const queryClient = useQueryClient()
  // 검색 조건은 주소에 남겨 문서를 열었다 뒤로 와도 유지한다 (?q= &team= &pending=1)
  const [params, setParams] = useSearchParams()
  const setParam = (key: string, value: string) =>
    setParams(
      (prev) => {
        const next = new URLSearchParams(prev)
        if (value) next.set(key, value)
        else next.delete(key)
        return next
      },
      { replace: true },
    )
  const teamParam = params.get('team')
  // 프로젝트를 바꿔 없는 팀이 됐으면 모든 팀으로 본다
  const team = teams.some((t) => t.name === teamParam) ? teamParam! : ALL_TEAMS
  const pendingOnly = params.get('pending') === '1'
  // 검색어는 주소가 늦게 바뀌어 한글 입력이 끊기지 않도록 따로 들고 있고, 메뉴 등으로 새로 들어오면 주소에 맞춘다
  const [keyword, setKeyword] = useState(params.get('q') ?? '')
  const location = useLocation()
  const navigationType = useNavigationType()
  const [seenKey, setSeenKey] = useState(location.key)
  if (navigationType !== 'REPLACE' && location.key !== seenKey) {
    setSeenKey(location.key)
    setKeyword(params.get('q') ?? '')
  }
  const [historyDoc, setHistoryDoc] = useState<DocumentSummary | null>(null)
  const [deleteTarget, setDeleteTarget] = useState<DocumentSummary | null>(null)
  const [deleteConfirmation, setDeleteConfirmation] = useState('')

  const canDelete = (doc: DocumentSummary) =>
    isPM || (isPL && doc.projectTeamId !== null && doc.projectTeamId === project.my_project_team_id)

  const deletion = useMutation({
    mutationFn: deleteDocument,
    onSuccess: async (_, documentId) => {
      queryClient.setQueryData(
        documentQueries.list(project.project_id).queryKey,
        (old) => old?.filter((doc) => doc.documentId !== documentId),
      )
      setDeleteTarget(null)
      setDeleteConfirmation('')
      setHistoryDoc((old) => old?.documentId === documentId ? null : old)
      await Promise.all([
        queryClient.invalidateQueries({ queryKey: ['documents'] }),
        queryClient.invalidateQueries({ queryKey: ['projects', project.project_id] }),
        queryClient.invalidateQueries({ queryKey: ['notifications'] }),
      ])
    },
  })

  const {
    data: documents = [],
    isLoading,
    isError,
    refetch,
  } = useQuery(documentQueries.list(project.project_id))

  // HEAD 가 없는 최초 제출본은 문서 목록에 없다. 대시보드 승인 대기 건수와 같은 조회로 함께 보여 준다
  const approvalsQuery = useQuery({
    ...projectQueries.pendingApprovals(project.project_id),
    enabled: pendingOnly,
  })
  const approvals = (approvalsQuery.data ?? []).filter(
    (a) => (team === ALL_TEAMS || a.team === team) && a.doc.includes(keyword.trim()),
  )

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
    setKeyword('')
    setParams({}, { replace: true })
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
            onChange={(e) => {
              setKeyword(e.target.value)
              setParam('q', e.target.value.trim())
            }}
            placeholder="문서명 또는 요약 검색"
            aria-label="문서 검색"
            className="h-10 w-full rounded-md border border-background-600/70 bg-background-800/50 pl-9 pr-3 text-body text-foreground-100 outline-none transition placeholder:text-foreground-600 focus:border-primary-500/60"
          />
        </div>
        <div className="flex items-center gap-2">
          <SelectBox
            value={team}
            onChange={(e) => setParam('team', e.target.value === ALL_TEAMS ? '' : e.target.value)}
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
            onClick={() => setParam('pending', pendingOnly ? '' : '1')}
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
          {pendingOnly
            ? `내가 승인할 요청 ${approvals.length}건 · 검토 중인 HEAD 문서 ${filtered.length}건`
            : filtered.length === documents.length
              ? `${documents.length}건`
              : `${filtered.length} / ${documents.length}건`}
        </span>
      </section>

      {pendingOnly && approvalsQuery.isError && (
        <QueryError
          message="승인 요청을 불러오지 못했습니다."
          onRetry={() => approvalsQuery.refetch()}
        />
      )}
      {pendingOnly && approvals.length > 0 && (
        <section className="panel overflow-hidden" aria-labelledby="pending-approvals-title">
          <h2
            id="pending-approvals-title"
            className="border-b border-background-700/60 px-5 py-2.5 text-small font-medium text-foreground-300"
          >
            내가 승인할 요청
          </h2>
          <ul className="divide-y divide-background-800/80">
            {approvals.map((approval) => (
              <li key={approval.id}>
                <Link
                  to={`/versions/${approval.versionId}`}
                  className="group flex cursor-pointer items-center gap-3 px-5 py-3.5 transition hover:bg-background-800/50"
                >
                  <span className="flex h-9 w-9 shrink-0 items-center justify-center rounded-sm bg-primary-500/10 text-lead text-primary-200">
                    <i className="ri-shield-check-line" aria-hidden />
                  </span>
                  <span className="min-w-0 flex-1">
                    <span className="block truncate text-body font-medium text-foreground-100 transition group-hover:text-primary-200">
                      {approval.doc}
                    </span>
                    <span className="mt-0.5 block truncate text-small text-foreground-500">
                      {approval.team} · {approval.submitter} · {approval.time} 제출
                    </span>
                  </span>
                  <Badge tone="warning" dot className="shrink-0">
                    승인 대기
                  </Badge>
                </Link>
              </li>
            ))}
          </ul>
        </section>
      )}

      {isLoading && <SkeletonRows rows={5} />}
      {isError && (
        <QueryError message="HEAD 문서를 불러오지 못했습니다." onRetry={() => refetch()} />
      )}

      {!isLoading && !isError && (
        // 문서는 이름·버전·공개 범위·반영일을 줄 맞춰 비교해야 해서 카드 격자 대신 목록 하나로 보여 준다
        <section className="panel overflow-hidden">
          <div className="hidden grid-cols-[minmax(0,1fr)_96px_120px_150px_88px] gap-4 border-b border-background-700/60 py-2.5 pl-5 pr-[100px] text-caption text-foreground-500 lg:grid">
            <span>문서</span>
            <span>버전</span>
            <span>공개 범위</span>
            <span>최근 반영</span>
            <span className="text-right">변경</span>
          </div>

          {filtered.length === 0 ? (
            <div className="flex flex-col items-center justify-center gap-2 py-16 text-center">
              <i className="ri-file-search-line text-heading text-foreground-500" />
              <p className="text-body text-foreground-300">
                {pendingOnly && approvals.length > 0
                  ? '새 버전을 검토 중인 HEAD 문서는 없습니다.'
                  : '조건에 맞는 문서가 없습니다.'}
              </p>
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
                  <div className="flex w-20 shrink-0 items-start justify-center pt-3.5 lg:items-center lg:pt-0">
                    <button
                      type="button"
                      onClick={() => setHistoryDoc(doc)}
                      aria-label={`${doc.name} 이력 보기`}
                      title="이력 보기"
                      className="flex h-8 w-8 cursor-pointer items-center justify-center rounded-sm text-foreground-500 transition hover:bg-background-800 hover:text-foreground-100"
                    >
                      <i className="ri-history-line text-lead" />
                    </button>
                    {canDelete(doc) && (
                      <button
                        type="button"
                        disabled={doc.pending || deletion.isPending}
                        onClick={() => {
                          deletion.reset()
                          setDeleteConfirmation('')
                          setDeleteTarget(doc)
                        }}
                        aria-label={`${doc.name} 삭제`}
                        title={doc.pending ? '승인 대기 중인 버전을 먼저 처리해주세요.' : '문서 삭제'}
                        className="flex h-8 w-8 cursor-pointer items-center justify-center rounded-sm text-foreground-500 transition hover:bg-red-500/10 hover:text-red-300 disabled:cursor-not-allowed disabled:opacity-40"
                      >
                        <i className="ri-delete-bin-line text-lead" />
                      </button>
                    )}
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
      {deleteTarget && (
        <ConfirmDialog
          title="HEAD 문서 삭제"
          confirmLabel="문서 삭제"
          danger
          pending={deletion.isPending}
          confirmDisabled={deleteConfirmation !== deleteTarget.name}
          error={deletion.error ? errorMessage(deletion.error, '문서를 삭제하지 못했습니다.') : ''}
          onConfirm={() => {
            if (deleteConfirmation === deleteTarget.name) deletion.mutate(deleteTarget.documentId)
          }}
          onClose={() => { if (!deletion.isPending) setDeleteTarget(null) }}
        >
          <p><span className="break-all font-medium text-foreground-100">{deleteTarget.name}</span> 문서를 삭제하시겠습니까?</p>
          <p className="mt-2">문서는 목록과 검색 결과에서 사라지며, 원본 파일과 버전 이력은 30일 후 영구 삭제됩니다. 감사 로그는 보관됩니다.</p>
          <label className="mt-4 block text-foreground-300">
            삭제하려면 위 파일 이름을 정확히 입력해주세요.
            <input
              type="text"
              value={deleteConfirmation}
              onChange={(e) => setDeleteConfirmation(e.target.value)}
              placeholder="파일 이름 입력"
              autoComplete="off"
              autoCapitalize="none"
              spellCheck={false}
              disabled={deletion.isPending}
              className="mt-2 h-10 w-full rounded-md border border-background-600/70 bg-background-800/50 px-3 text-body text-foreground-100 outline-none transition placeholder:text-foreground-600 focus:border-primary-500/60 disabled:opacity-60"
            />
          </label>
        </ConfirmDialog>
      )}
    </Page>
  )
}

export default DocumentsPage
