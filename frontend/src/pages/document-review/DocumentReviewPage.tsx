import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query'
import { useEffect, useState } from 'react'
import { Link, Navigate, useLocation, useNavigate, useParams } from 'react-router'

import {
  APPROVAL_POLICY_LABEL,
  documentQueries,
  downloadVersionFile,
  REVIEW_MOCKED,
  reviewFromVersion,
  setApprovalPolicy,
  type ApprovalPolicy,
  type SubmissionStatus,
} from '../../api/documents'
import { errorMessage, saveFile } from '../../api/client'
import { projectQueries } from '../../api/project'
import DiffView from '../../components/DiffView'
import DocumentHistoryDrawer from '../../components/DocumentHistoryDrawer'
import { QueryError, Skeleton } from '../../components/QueryState'
import Toast from '../../components/Toast'
import { useCurrentUser, useSelectProject } from '../../hooks/useAuth'
import { useReadResultsOnVisit } from '../../hooks/useNotificationRead'
import { useToast } from '../../hooks/useToast'
import AnalysisNotices from '../../components/AnalysisNotices'
import ApprovalPanel, { type ApprovalStatus } from './ApprovalPanel'
import OwnerResponsePanel from './OwnerResponsePanel'
import ReviewSidebar from './ReviewSidebar'
import SubmitterPanel from './SubmitterPanel'

const POLICIES: ApprovalPolicy[] = ['REQUIRED', 'SKIP']

const STATUS_TO_APPROVAL: Record<SubmissionStatus, ApprovalStatus> = {
  PENDING: 'pending',
  APPROVED: 'approved',
  REJECTED: 'rejected',
  CANCELED: 'canceled',
}

// 제출 버전 라벨. 승인 결과 알림 링크로 처리 끝난 버전을 열어도 상태가 맞게 보이도록
const CANDIDATE_LABEL: Record<ApprovalStatus, string> = {
  pending: '검토 중',
  approved: '승인됨',
  rejected: '반려됨',
  canceled: '제출 취소됨',
}

function Divider({ height = 'h-2.5' }: { height?: string }) {
  return <span className={`${height} w-px bg-background-600`} />
}

function DocumentReviewPage() {
  const { docId, versionId } = useParams()
  return <DocumentReview key={`${docId ?? ""}:${versionId ?? ""}`} />
}

function DocumentReview() {
  // /documents/:docId (문서 기준, 목업 검토 데이터) 또는 /versions/:versionId (승인 대기 목록 등, 백엔드 버전 상세)
  const params = useParams()
  const versionId = Number(params.versionId ?? 0)
  const invalidVersion = params.versionId != null && (!Number.isSafeInteger(versionId) || versionId <= 0)
  const queryClient = useQueryClient()
  const { user, teamName, can, project, projects } = useCurrentUser()
  const selectProject = useSelectProject()
  const navigate = useNavigate()
  const location = useLocation()
  const toast = useToast()

  // 승인·반려 직후 화면에 바로 보이도록 서버 상태 위에 덮어쓴다 ("되돌리기"는 데모용)
  const [historyOpen, setHistoryOpen] = useState(false)
  const [statusOverride, setStatusOverride] = useState<ApprovalStatus | null>(null)

  const {
    data: detail,
    error: detailError,
    refetch: refetchDetail,
  } = useQuery({ ...documentQueries.version(versionId), enabled: !invalidVersion && versionId > 0 })
  // 알림은 모든 프로젝트 것이 함께 온다. 다른 프로젝트의 문서를 열면 그 프로젝트로 바꿔야
  // 팀·역할이 맞아 응답·승인 영역이 보인다
  const docProject =
    detail && detail.project_id !== project.project_id
      ? projects.find((p) => p.project_id === detail.project_id)
      : undefined
  const switchTo = docProject?.project_id
  const switchName = docProject?.name
  useEffect(() => {
    if (switchTo == null) return
    let canceled = false
    // 새 프로젝트 정보를 먼저 받아 둔다. 없는 채로 바꾸면 화면들이 프로젝트를 찾지 못해 렌더링 오류가 난다
    void Promise.all([
      queryClient.prefetchQuery(projectQueries.detail(switchTo)),
      queryClient.prefetchQuery(projectQueries.teams(switchTo)),
    ]).then(() => {
      if (canceled) return
      selectProject(switchTo)
      // 화면이 다시 그려져도 안내가 남도록 주소 기록에 실어 두고, 열린 화면이 보여 준다
      navigate(location.pathname, { replace: true, state: { switchedTo: switchName } })
    })
    return () => {
      canceled = true
    }
    // 바꿀 프로젝트가 정해졌을 때 한 번만 실행한다
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [switchTo])

  const switchedTo = (location.state as { switchedTo?: string } | null)?.switchedTo
  const showToast = toast.show
  useEffect(() => {
    if (!switchedTo || switchTo != null) return
    showToast(`이 문서가 속한 '${switchedTo}' 프로젝트로 전환했습니다.`)
    // 새로고침·뒤로 가기 때 다시 뜨지 않게 지운다
    navigate(location.pathname, { replace: true, state: null })
  }, [switchedTo, switchTo, showToast, navigate, location.pathname])

  // 버전이 실제로 열렸을 때만 이 버전의 승인 결과 알림을 읽음 처리한다
  useReadResultsOnVisit(versionId, detail !== undefined)
  const docId = versionId ? (detail ? String(detail.document_id) : '') : (params.docId ?? '')
  // 버전 API에 없는 팀별 확인·요약 검증 등은 아직 목업(/documents/{id}/review)에만 있다.
  // 버전 화면은 실서버 모드에서 부르지 않고 빈 값으로 둔다 (/documents/:docId 는 목업 전용 화면이라 그대로 부른다)
  const { data: mockReview, isLoading: mockLoading, error: mockError, refetch: refetchMock } = useQuery({
    ...documentQueries.review(docId),
    enabled: docId !== '' && REVIEW_MOCKED,
    retry: versionId ? false : 3,
  })
  // isPending 은 꺼진 조회에서도 true 라 isLoading(실제로 불러오는 중)으로 기다린다
  const review = versionId
    ? detail && !mockLoading
      ? reviewFromVersion(detail, mockReview)
      : undefined
    : mockReview

  const policyMutation = useMutation({
    mutationFn: (policy: ApprovalPolicy) => setApprovalPolicy(docId, policy),
    onSuccess: (_, policy) => {
      queryClient.invalidateQueries({ queryKey: ['documents'] })
      toast.show(
        policy === 'SKIP'
          ? '승인 생략 문서로 바꿨습니다. 다음 제출부터 승인 없이 바로 반영됩니다.'
          : '승인 필수 문서로 바꿨습니다.',
      )
    },
    onError: (err) => toast.show(errorMessage(err, '승인 설정을 저장하지 못했습니다.')),
  })

  // 원본 다운로드: 화면에 열린 버전의 파일. 서버가 남긴 다운로드 기록이 이력에 바로 보이도록 다시 불러온다
  const downloadMutation = useMutation({
    mutationFn: () => downloadVersionFile(versionId),
    onSuccess: ({ blob, filename }) => {
      saveFile(blob, filename ?? review?.name ?? 'document')
      queryClient.invalidateQueries({ queryKey: ['documents', docId, 'history'] })
      toast.show('원본 파일을 내려받았습니다.')
    },
    onError: (err) => toast.show(errorMessage(err, '원본 파일을 내려받지 못했습니다.')),
  })

  // 실서버에서 /documents/:docId (옛 링크·즐겨찾기) 로 들어오면 그 문서의 HEAD 버전 화면으로 보낸다
  const legacyDocPath = !params.versionId && !REVIEW_MOCKED
  const { data: projectDocs, isSuccess: docsLoaded, error: docsError, refetch: refetchDocs } = useQuery({
    ...documentQueries.list(project.project_id),
    enabled: legacyDocPath,
  })

  if (invalidVersion) return <QueryError message="잘못된 버전 주소입니다." hint={null} />
  if (legacyDocPath && docsError) return <QueryError message="문서 목록을 불러오지 못했습니다." onRetry={() => void refetchDocs()} />
  if (!versionId && mockError) return <QueryError message="문서를 열 수 없습니다." onRetry={() => void refetchMock()} />
  if (legacyDocPath) {
    const target = projectDocs?.find((d) => d.id === docId)
    if (target) return <Navigate to={`/versions/${target.headVersionId}`} replace />
    if (docsLoaded) {
      return (
        <div className="py-16 text-center">
          <p className="text-body text-foreground-400">
            문서를 찾을 수 없습니다. 삭제됐거나 열람 권한이 없는 문서입니다.
          </p>
          <Link
            to="/documents"
            className="mt-4 inline-flex text-body text-primary-300 transition hover:text-primary-200"
          >
            HEAD 문서 목록으로
          </Link>
        </div>
      )
    }
  }
  if (versionId && detailError) {
    return (
      <QueryError
        message="이 버전을 열 수 없습니다."
        hint="권한이 없거나 저장된 분석 결과가 없는 버전입니다. 일시적인 오류라면 다시 시도해 주세요."
        onRetry={() => refetchDetail()}
      />
    )
  }
  if (!review || docProject) {
    return (
      <div role="status" aria-label="문서를 불러오는 중" className="space-y-5 pb-16">
        <Skeleton className="h-4 w-60" />
        <Skeleton className="h-9 w-96 max-w-full" />
        <Skeleton className="h-4 w-72 max-w-full" />
        <div className="grid gap-5 lg:grid-cols-[1fr_320px]">
          <Skeleton className="h-[420px]" />
          <Skeleton className="h-[420px]" />
        </div>
      </div>
    )
  }

  const approvalStatus = (REVIEW_MOCKED ? statusOverride : null) ?? STATUS_TO_APPROVAL[review.status]
  // HEAD 를 덮어쓰는 부분이 실제로 있을 때만 경고한다 (백엔드가 없으면 count 0)
  const showOverwrite = review.overwrite.count > 0
  const isSubmitter = review.submitterUserId != null ? review.submitterUserId === user.user_id : REVIEW_MOCKED && review.submitter === user.name
  // 승인 요청은 제출자가 고른 승인권자 1명에게 간다. PM·PL 본인 제출은 자기 승인
  const isMyApproval =
    can.approve && (review.approverUserId != null ? review.approverUserId === user.user_id : REVIEW_MOCKED && review.approver === user.name) && (!isSubmitter || can.selfApprove)

  return (
    <div className="space-y-6 pb-12">
      <div className="flex items-center gap-2 text-small text-foreground-500">
        <Link to="/documents" className="cursor-pointer transition hover:text-primary-300">
          HEAD 문서
        </Link>
        <i className="ri-arrow-right-s-line text-body" />
        <span className="text-foreground-300">{review.name}</span>
        <Divider height="h-3" />
        <span>
          {review.team} · {review.scope}
        </span>
      </div>

      <section className="flex flex-col gap-4 lg:flex-row lg:items-start lg:justify-between">
        <div>
          <div className="flex flex-wrap items-center gap-2">
            <h1 className="text-[24px] font-semibold leading-tight tracking-[-0.02em] text-foreground-50">
              {review.name}
            </h1>
            <span className="flex items-center gap-1 text-small">
              <span className="rounded-sm border border-background-600 bg-background-800/70 px-1.5 py-0.5 text-foreground-300">
                HEAD {review.headVersion}
              </span>
              <i className="ri-arrow-right-line text-caption text-foreground-600" />
              <span className="rounded-sm border border-primary-500/30 px-1.5 py-0.5 text-primary-300">
                {review.candidateVersion} {CANDIDATE_LABEL[approvalStatus]}
              </span>
            </span>
          </div>
          <p className="mt-2 flex flex-wrap items-center gap-x-2.5 gap-y-1 text-small text-foreground-500">
            <span className="flex items-center gap-1">
              <i className="ri-user-line text-body" /> {review.team} · {review.owner}
            </span>
            <Divider />
            <span>제출 {review.submittedAt}</span>
            <Divider />
            <span>기준 버전 {review.baseVersion}</span>
            <Divider />
            <span>
              {review.ext} · {review.size}
              {/* 줄 수는 버전 API에 없어 실서버에서는 0이다. 값이 있을 때만 보인다 */}
              {review.lines > 0 && ` · ${review.lines}줄`}
            </span>
          </p>
        </div>

        <div className="flex flex-wrap items-center gap-2">
          {can.setApprovalPolicy(review.team) && (
            <div
              role="group"
              aria-label="문서 승인 설정"
              className="flex h-10 items-center gap-0.5 rounded-md border border-background-700/70 bg-background-900/60 p-1"
            >
              {POLICIES.map((policy) => (
                <button
                  key={policy}
                  type="button"
                  aria-pressed={review.approvalPolicy === policy}
                  disabled={policyMutation.isPending}
                  onClick={() => review.approvalPolicy !== policy && policyMutation.mutate(policy)}
                  className={`h-[30px] cursor-pointer whitespace-nowrap rounded-sm px-3 text-small transition ${review.approvalPolicy === policy ? 'bg-background-700 font-medium text-foreground-50 shadow-[0_1px_2px_rgb(0_0_0/0.25)]' : 'text-foreground-400 hover:text-foreground-100'}`}
                >
                  {APPROVAL_POLICY_LABEL[policy]}
                </button>
              ))}
            </div>
          )}
          {docId && (
            <button
              type="button"
              onClick={() => setHistoryOpen(true)}
              className="flex h-10 cursor-pointer items-center gap-1.5 whitespace-nowrap rounded-md border border-background-600/80 px-3 text-body text-foreground-200 transition hover:border-background-500 hover:bg-background-800/60"
            >
              <i className="ri-history-line text-subtitle" /> 이력
            </button>
          )}
          {/* 목업 문서 화면(/documents/:docId)에는 버전 ID가 없어 받을 파일이 없다 */}
          <button
            type="button"
            disabled={!versionId || downloadMutation.isPending}
            onClick={() => downloadMutation.mutate()}
            className="flex h-10 cursor-pointer items-center disabled:cursor-not-allowed disabled:opacity-50 gap-1.5 whitespace-nowrap rounded-md border border-background-600/80 px-3 text-body text-foreground-200 transition hover:border-background-500 hover:bg-background-800/60"
          >
            <i className="ri-download-2-line text-subtitle" /> 원본 다운로드
          </button>
        </div>
      </section>

      {showOverwrite && (
        <div className="rounded-lg border border-amber-400/25 bg-amber-400/[0.06] p-3.5">
          <p className="flex items-start gap-1.5 text-body leading-relaxed text-amber-200">
            <i className="ri-alert-line mt-0.5 text-subtitle" />
            {review.overwrite.message}
          </p>
          <p className="mt-2 text-caption leading-relaxed text-foreground-500">
            그대로 반영하면 먼저 반영된 변경이 사라집니다. 제출자에게 최신 HEAD와 병합을 요청하세요.
          </p>
        </div>
      )}

      <AnalysisNotices pii={review.pii} audience="approver" />

      <div className="grid grid-cols-1 gap-5 xl:grid-cols-[minmax(0,1fr)_340px]">
        <section className="panel overflow-clip">
          {/* 비교 대상은 제출 때의 기준 버전 (승인 뒤 HEAD 가 바뀌어도 그대로) */}
          <DiffView
            oldLabel={`이전 ${review.baseVersion}`}
            newLabel={`${review.candidateVersion} · ${CANDIDATE_LABEL[approvalStatus]}`}
            view={review.view}
            firstVersion={review.baseVersion === '없음'}
          />
          <div className="flex flex-wrap items-center gap-2 px-5 py-3 text-small text-foreground-500">
            <i className="ri-information-line text-body" />
            텍스트 문단만 비교합니다. 서식과 문서 안 이미지 변경은 추적하지 않습니다.
            <span className="ml-auto uppercase tracking-[0.14em] text-foreground-600">
              {review.parser.engine} 파싱
              {review.parser.paragraphCount != null && ` · 문단 ${review.parser.paragraphCount}개`}
            </span>
          </div>
        </section>

        <ReviewSidebar
          review={review}
          approvalStatus={approvalStatus}
          onResetApproval={REVIEW_MOCKED ? () => setStatusOverride('pending') : undefined}
        />
      </div>

      {/* 실서버에서는 이 버전의 변경 알림을 받은 사람만 응답할 수 있다 */}
      {can.respond &&
        review.teams.some((t) => t.name === teamName) &&
        (REVIEW_MOCKED || review.changeNotification) && (
          <OwnerResponsePanel review={review} team={teamName} onNotify={toast.show} />
        )}

      {isSubmitter && <SubmitterPanel review={review} onNotify={toast.show} />}

      {isMyApproval && review.status !== 'CANCELED' && (
        <ApprovalPanel
          review={review}
          status={approvalStatus}
          showOverwrite={showOverwrite}
          selfApproval={isSubmitter}
          onStatusChange={REVIEW_MOCKED ? setStatusOverride : undefined}
          onNotify={toast.show}
        />
      )}

      {historyOpen && docId && (
        <DocumentHistoryDrawer
          documentId={Number(docId)}
          documentName={review.name}
          onClose={() => setHistoryOpen(false)}
        />
      )}

      <Toast message={toast.message} />
    </div>
  )
}

export default DocumentReviewPage
