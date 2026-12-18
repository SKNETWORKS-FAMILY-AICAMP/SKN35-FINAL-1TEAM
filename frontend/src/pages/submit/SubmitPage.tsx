import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query'
import { useEffect, useRef, useState } from 'react'
import { Link } from 'react-router'

import { ApiError, errorMessage } from '../../api/client'
import {
  documentQueries,
  startDocumentAnalysis,
  uploadDocumentFile,
  type Scope,
  type DocumentSummary,
  type StartAnalysisBody,
} from '../../api/documents'
import { projectQueries } from '../../api/project'
import {
  requestApproval,
  retryImpactJudgment,
  submissionQueries,
  type ApprovalMode,
  type ApprovalRequestBody,
  type SubmissionMode,
} from '../../api/submissions'
import { useCurrentUser } from '../../hooks/useAuth'
import AnalyzingStep from './AnalyzingStep'
import ReviewStep from './ReviewStep'
import { sameNameKey } from './nameSimilarity'
import UploadStep, { type OtherTeamMatch } from './UploadStep'
import Page from '../../components/Page'

const STEPS = ['업로드', '변경 분석', '영향 팀 확인', '승인 요청']

// 분석이 실패하면 이만큼은 분석 화면을 보여 준 뒤 업로드 화면으로 돌아간다 (바로 튕기면 눌렀는지 모른다)
const MIN_ANALYZING_MS = 1500

// 고른 기준 문서가 그 사이 바뀌었다는 서버 응답 (_validate_submission 의 409: HEAD 불일치·승인 대기 중인 버전).
// 같은 409 라도 다른 사유(이미 승인 요청한 파일 등)는 목록을 다시 불러와도 풀리지 않아 문구로 가른다
const isBaseConflict = (err: unknown) =>
  err instanceof ApiError && err.status === 409 && /HEAD|승인 대기 중인 버전/.test(err.message)

const STEP_BADGE = {
  done: 'border-accent-500/40 bg-accent-500/15 text-accent-300',
  active: 'border-primary-500 bg-primary-500 text-background-950 shadow-glow',
  idle: 'border-background-600 text-foreground-500',
}

function Stepper({ current }: { current: number }) {
  return (
    <section className="panel flex flex-wrap items-center gap-2 p-2 md:gap-3 md:p-3">
      {STEPS.map((label, i) => {
        const state = i < current ? 'done' : i === current ? 'active' : 'idle'
        return (
          <div key={label} className="flex flex-1 items-center gap-2">
            <span
              className={`flex h-6 w-6 shrink-0 items-center justify-center rounded-full border text-caption ${STEP_BADGE[state]}`}
            >
              {state === 'done' ? <i className="ri-check-line text-body" /> : i + 1}
            </span>
            <span
              className={`whitespace-nowrap text-small ${state === 'idle' ? 'text-foreground-500' : 'text-foreground-100'}`}
            >
              {label}
            </span>
            {i < STEPS.length - 1 && <span className="h-px flex-1 bg-background-700/80" />}
          </div>
        )
      })}
    </section>
  )
}

function SubmitPage() {
  const { user, project, can, isPM, teams } = useCurrentUser()
  const [file, setFile] = useState<File | null>(null)
  // 파일을 고르자마자 올려 받은 ID. 서버는 이때부터 파싱·마스킹·인젝션 검사를 미리 한다
  const [uploadId, setUploadId] = useState<string | null>(null)
  // 분석 실패 문구. 업로드 화면으로 돌아가 위에 보여 준다 (AI 지시로 보이는 문장, 읽을 수 없는 파일 등)
  const [failure, setFailure] = useState('')
  const startedAt = useRef(0)
  const [mode, setMode] = useState<SubmissionMode>('existing')
  const [documentId, setDocumentId] = useState<string | null>(null)
  // 분석 시작 응답의 version_id (Redis 임시 ID). 분석 결과·영향 팀·승인 요청을 이 값으로 부른다
  const [submission, setSubmission] = useState<{
    versionId: number
    fileName: string
    doc: DocumentSummary | undefined
    scope: Scope
    approvalMode: ApprovalMode
    approverName: string
    ownerTeamName: string | undefined
  } | null>(null)
  const versionId = submission?.versionId ?? null
  const [approvalSent, setApprovalSent] = useState<{
    teamCount: number
    minor: boolean
    mode: ApprovalMode
    versionNumber: number | null
    savedVersionId: number // 승인 요청으로 생긴 실제 DB version_id (검토 화면 주소)
  } | null>(null)
  const [approverId, setApproverId] = useState<number | null>(null)

  const documentList = useQuery(documentQueries.list(project.project_id))
  const documents = documentList.data ?? []
  // 목록을 받기 전에는 '문서 없음'으로 보지 않는다. 받기 전에 새 문서로 돌리면 기존 문서를 또 만들 수 있다
  const documentsState = documentList.isSuccess
    ? 'ready'
    : documentList.isError
      ? 'error'
      : 'loading'
  // 새 버전을 올릴 수 있는 문서: PM 은 프로젝트의 모든 문서, 그 외는 내 팀 문서 (팀은 id 로 맞춘다)
  const baseDocuments = isPM
    ? documents
    : documents.filter(
        (d) => d.projectTeamId != null && d.projectTeamId === project.my_project_team_id,
      )
  const selectedMode = documentsState === 'ready' && baseDocuments.length === 0 ? 'new' : mode
  // 기준 문서는 사용자가 직접 고른다. 첫 문서를 자동으로 잡으면 엉뚱한 문서와 비교하게 된다
  const selectedDoc =
    selectedMode === 'existing' ? baseDocuments.find((d) => d.id === documentId) : undefined
  // 새 버전은 문서 소유 팀으로, 새 문서는 내 팀으로 제출한다 (팀 없는 PM 은 null)
  const ownerTeamId = selectedDoc ? selectedDoc.projectTeamId : project.my_project_team_id

  // 승인권자 후보: PM + 내 팀 PL (본인 제외)
  const { data: approverList } = useQuery(projectQueries.approvers(project.project_id))
  const approvers = approverList?.approvers ?? []
  const selectedApprover = approvers.find((m) => m.project_member_id === approverId) ?? approvers[0]
  // PM·PL 은 자기 승인, 승인 생략 문서는 바로 반영. 이때는 내 project_member_id 를 보낸다
  const { data: members = [] } = useQuery(projectQueries.members(project.project_id))
  const myMemberId = members.find((m) => m.user_id === user.user_id)?.project_member_id

  // 다른 팀 문서는 소유 팀만 새 버전을 올린다. 올린 파일이 다른 팀 문서와 이름이 같으면 누구에게 요청할지 알려 준다.
  // 판정은 정리한 이름(확장자·버전 표기·기호 제외)의 완전 일치만 쓴다. 비슷한 정도로 판단하면 엉뚱한 안내가 뜬다.
  // 내 팀에도 같은 이름 문서가 있으면 내 문서로 보고 알리지 않는다 (팀 내부 문서는 목록에 없어 대상이 아니다)
  const otherTeamMatch = ((): OtherTeamMatch | undefined => {
    if (isPM || !file) return undefined
    if (baseDocuments.some((d) => sameNameKey(d.name, file.name))) return undefined
    const other = documents.find(
      (d) => !baseDocuments.includes(d) && sameNameKey(d.name, file.name),
    )
    if (!other) return undefined
    const ownerTeamId = other.projectTeamId
    // 팀 없는 PM 문서는 PM 에게, 팀 문서는 그 팀 PL 에게 요청한다
    const contacts = members
      .filter((m) =>
        ownerTeamId == null
          ? m.role === 'PM'
          : m.role === 'PL' && m.project_team_id === ownerTeamId,
      )
      .map((m) => m.name)
    return { doc: other, contactRole: ownerTeamId == null ? 'PM' : 'PL', contacts }
  })()
  const approvalMode: ApprovalMode =
    selectedDoc?.approvalPolicy === 'SKIP'
      ? 'skip'
      : can.selfApprove || approverList?.self_approval
        ? 'self'
        : 'approver'
  // 공개 범위: 고르기 전에는 기존 문서면 지금 범위, 새 문서면 프로젝트 내부.
  // 문서를 바꾸면 그 문서의 범위로 다시 맞춘다 (docKey 로 어느 문서에서 고른 값인지 기억)
  const [scopeChoice, setScopeChoice] = useState<{ docKey: string; scope: Scope } | null>(null)
  const docKey = selectedMode === 'existing' ? (selectedDoc?.id ?? '') : 'new'
  const previousScope = selectedMode === 'existing' ? selectedDoc?.scope : undefined
  const scope: Scope =
    scopeChoice?.docKey === docKey ? scopeChoice.scope : (previousScope ?? '프로젝트 내부')
  // 팀 없는 PM 문서는 서버가 팀 내부를 거절한다
  const teamScopeAllowed = ownerTeamId != null

  const approverMemberId =
    approvalMode === 'approver' ? selectedApprover?.project_member_id : myMemberId

  const upload = useMutation({
    mutationFn: (target: File) => uploadDocumentFile(target, project.project_id),
  })

  // 서버가 알려 준 중복 후보 (지금 파일의 업로드 결과일 때만)
  const duplicates = uploadId != null ? (upload.data?.duplicates ?? []) : []
  const sameFileDocs = duplicates.filter((d) => d.reasons.includes('SAME_FILE'))
  // 같은 이름은 새 문서가 들어갈 자리(내 팀, PM 은 전체)에서만 본다. 다른 팀 문서는 otherTeamMatch 가 안내한다
  const nameDuplicate = duplicates.find(
    (d) =>
      d.reasons.includes('SAME_NAME') && (isPM || d.project_team_id === project.my_project_team_id),
  )

  const create = useMutation({
    mutationFn: async (input: { body: StartAnalysisBody; context: Omit<NonNullable<typeof submission>, 'versionId'> }) => {
      // 팀 없이 제출할 수 있는 건 PM 뿐이다 (PM 문서로 저장된다)
      if (!input.body.projectTeamId && !isPM)
        throw new Error('소속 팀이 없어 제출할 수 없습니다.')
      if (!input.body.approverMemberId) throw new Error('승인자를 선택해 주세요.')
      return startDocumentAnalysis(input.body)
    },
    onMutate: () => {
      startedAt.current = Date.now()
      setFailure('')
    },
    onSuccess: (started, input) => setSubmission({ ...input.context, versionId: started.version_id }),
    // 그 사이 다른 버전이 승인되면 목록을 새로 받아 최신 HEAD 로 다시 고르게 한다 (창 포커스로는 다시 불러오지 않는다)
    onError: (err) => {
      if (isBaseConflict(err)) void documentList.refetch()
    },
  })

  // 파일을 바꾸면 이전 업로드·실패 문구는 버리고 새로 올린다.
  // mutate 에 준 콜백은 마지막 호출에만 불리므로, 파일을 빨리 바꿔도 이전 파일의 ID 가 들어오지 않는다
  const changeFile = (next: File | null) => {
    if (create.isPending) return
    setFile(next)
    setUploadId(null)
    setFailure('')
    upload.reset()
    if (next) {
      upload.mutate(next, {
        onSuccess: (uploaded) => setUploadId(uploaded.upload_id),
        onError: () => setFile(null), // 가드레일에 걸린 파일은 내려 두고 사유만 보여 준다
      })
    }
  }

  const { data: analysis, error: analysisError } = useQuery({
    ...documentQueries.analysis(versionId ?? 0),
    enabled: versionId != null && !approvalSent,
  })
  const analysisDone = analysis?.status === 'COMPLETED'
  // 분석이 경미한 변경으로 판단하면 승인권자·문서 설정과 관계없이 바로 반영된다 (새 문서는 경미가 아니다)
  const reviewMode: ApprovalMode = submission?.doc && analysis?.minor?.is_minor ? 'minor' : (submission?.approvalMode ?? approvalMode)
  const analysisFailed = !approvalSent && (analysis?.status === 'FAILED' || analysisError != null)
  const failureMessage = analysisError
    ? errorMessage(analysisError, '분석 상태를 불러오지 못했습니다.')
    : (analysis?.error ?? '문서를 읽지 못했습니다. 파일을 확인해 주세요.')

  // 영향 팀 판정·3줄 요약은 분석이 끝난 뒤에 조회한다
  const impact = useQuery({
    ...submissionQueries.impact(versionId ?? 0),
    enabled: versionId != null && analysisDone && !approvalSent,
  })

  // 판정이 실패했을 때 다시 시도. 응답(판정 중 상태)을 캐시에 넣으면 placeholder 라서 다시 조회가 이어진다
  const queryClient = useQueryClient()
  const retryJudge = useMutation({
    mutationFn: async (id: number) => {
      await queryClient.cancelQueries({ queryKey: submissionQueries.impact(id).queryKey })
      return retryImpactJudgment(id)
    },
    onSuccess: (data, id) => queryClient.setQueryData(submissionQueries.impact(id).queryKey, data),
  })

  const approval = useMutation({
    mutationFn: ({ id, body }: { id: number; body: ApprovalRequestBody }) => requestApproval(id, body),
    onError: (err) => {
      if (isBaseConflict(err)) void documentList.refetch()
    },
    onSuccess: (res, { body }) => {
      const mode = ({ NORMAL: 'approver', SELF: 'self', SKIP: 'skip', MINOR: 'minor' } as const)[res.approval_mode]
      setApprovalSent({
        teamCount: mode === 'minor' || submission?.scope === '팀 내부' ? 0 : body.teams.filter((team) => team !== submission?.ownerTeamName).length,
        minor: mode === 'minor',
        mode,
        versionNumber: res.version_number,
        savedVersionId: res.version_id,
      })
      void queryClient.invalidateQueries({ queryKey: ['documents'] })
      void queryClient.invalidateQueries({ queryKey: ['notifications'] })
      void queryClient.invalidateQueries({ queryKey: ['projects'] })
    },
  })

  const restart = () => {
    if (approval.isPending || retryJudge.isPending) return
    setSubmission(null)
    setApprovalSent(null)
    create.reset()
    approval.reset()
    retryJudge.reset()
  }

  // 제출을 마쳤으면 파일도 비워서 업로드 영역부터 다시 시작한다
  const startOver = () => {
    if (approval.isPending) return
    restart()
    changeFile(null)
  }

  // 분석이 실패하면 잠깐(MIN_ANALYZING_MS) 분석 화면을 보여 준 뒤 업로드 화면으로 돌아간다.
  // 파일은 고쳐서 다시 올려야 하므로 비우고, 문서·승인자 선택은 그대로 둔다
  const resetCreate = create.reset
  const resetUpload = upload.reset
  useEffect(() => {
    if (!analysisFailed) return
    const wait = Math.max(0, MIN_ANALYZING_MS - (Date.now() - startedAt.current))
    const timer = setTimeout(() => {
      setFailure(failureMessage)
      setSubmission(null)
      resetCreate()
      setFile(null)
      setUploadId(null)
      resetUpload()
    }, wait)
    return () => clearTimeout(timer)
  }, [analysisFailed, failureMessage, resetCreate, resetUpload])

  const currentStep = approvalSent ? 3 : analysisDone ? 2 : versionId != null ? 1 : 0

  return (
    <Page title="문서 업로드">
      <Stepper current={currentStep} />

      {currentStep === 0 && (
        <UploadStep
          file={file}
          mode={selectedMode}
          projectDocuments={documents}
          baseDocuments={baseDocuments}
          ownTeamOnly={!isPM}
          otherTeamMatch={otherTeamMatch}
          documentsState={documentsState}
          onRetryDocuments={() => void documentList.refetch()}
          sameFileDocs={sameFileDocs}
          nameDuplicate={nameDuplicate}
          selectedDoc={selectedDoc}
          approvers={approvers}
          approverId={selectedApprover?.project_member_id ?? null}
          approvalMode={approvalMode}
          uploading={upload.isPending}
          uploaded={uploadId != null}
          uploadError={upload.error ? errorMessage(upload.error, '파일을 올리지 못했습니다.') : ''}
          failure={failure}
          submitting={create.isPending}
          error={
            isBaseConflict(create.error)
              ? '그 사이 이 문서에 다른 버전이 승인됐거나 승인 요청이 생겼습니다. 문서 목록을 새로 불러왔으니 기준 문서를 다시 확인해 주세요.'
              : create.error ? errorMessage(create.error, create.error instanceof ApiError ? '분석을 시작하지 못했습니다.' : create.error.message) : ''
          }
          onFileChange={changeFile}
          onModeChange={setMode}
          onDocumentChange={setDocumentId}
          onApproverChange={setApproverId}
          scope={scope}
          previousScope={previousScope}
          teamScopeAllowed={teamScopeAllowed}
          onScopeChange={(next) => setScopeChoice({ docKey, scope: next })}
          onStart={() => {
            if (!uploadId || !file || !approverMemberId || create.isPending) return
            create.mutate({
              body: { uploadId, projectId: project.project_id, projectTeamId: ownerTeamId, approverMemberId, scope, documentId: selectedDoc?.documentId, baseVersionId: selectedDoc?.headVersionId },
              context: { fileName: file.name, doc: selectedDoc, scope, approvalMode, approverName: selectedApprover?.name ?? '', ownerTeamName: selectedDoc?.team ?? teams.find((team) => team.project_team_id === ownerTeamId)?.name },
            })
          }}
        />
      )}

      {currentStep === 1 && (
        <AnalyzingStep
          fileName={submission?.fileName ?? ''}
          compareLabel={
            submission?.doc ? `HEAD v${submission.doc.version}와 비교` : '새 문서 · HEAD 비교 없음'
          }
          isNewDocument={!submission?.doc}
          analysis={analysis}
        />
      )}

      {currentStep === 2 && analysis && (
        <ReviewStep
          analysis={analysis}
          isNewDocument={!submission?.doc}
          teamPrivate={submission?.scope === '팀 내부'}
          impact={impact.data}
          impactError={impact.isError}
          approvalMode={reviewMode}
          approverName={submission?.approverName ?? ''}
          submitting={approval.isPending}
          submitError={
            isBaseConflict(approval.error)
              ? '그 사이 이 문서에 다른 버전이 승인됐거나 승인 요청이 생겨, 이 분석으로는 승인 요청을 보낼 수 없습니다. "이전 단계로" 돌아가 최신 HEAD와 다시 비교해 주세요.'
              : approval.error
                ? errorMessage(approval.error, '승인 요청을 보내지 못했습니다.')
                : ''
          }
          onBack={restart}
          onRetryImpact={() => void impact.refetch()}
          retryingJudge={retryJudge.isPending}
          retryJudgeError={
            retryJudge.error ? errorMessage(retryJudge.error, '다시 시도하지 못했습니다.') : ''
          }
          onRetryJudge={() => { if (versionId != null) retryJudge.mutate(versionId) }}
          onRequestApproval={(body) => { if (versionId != null) approval.mutate({ id: versionId, body }) }}
        />
      )}

      {currentStep === 3 && (
        <section className="panel mx-auto max-w-xl p-6 text-center md:p-8">
          <span className="mx-auto flex h-12 w-12 items-center justify-center rounded-full border border-accent-500/40 text-accent-300">
            <i className="ri-checkbox-circle-line text-xl" />
          </span>
          <h2 className="mt-4 text-subtitle font-semibold text-foreground-50">
            {approvalSent?.minor
              ? '경미한 변경으로 HEAD에 반영했습니다'
              : approvalSent?.mode === 'approver'
                ? '승인 요청을 보냈습니다'
                : 'HEAD에 반영했습니다'}
          </h2>
          <p className="mt-1.5 text-body leading-relaxed text-foreground-400">
            {submission?.doc?.name ?? submission?.fileName}{approvalSent?.versionNumber != null ? ` v${approvalSent.versionNumber}` : ""} ·{' '}
            {submission?.scope !== '팀 내부' && `알림 대상 ${approvalSent?.teamCount}팀 · `}
            {approvalSent?.minor
              ? '승인과 영향 팀 알림 없이 반영했고, 변경 기록에 "자동 반영(경미)"로 남습니다.'
              : submission?.scope === '팀 내부'
                ? approvalSent?.mode === 'approver'
                  ? '승인자에게 알림이 갔습니다. 승인되면 소유 팀에 알림이 발송됩니다.'
                  : 'HEAD에 반영되어 소유 팀에 알림이 발송됩니다.'
                : approvalSent?.mode === 'approver'
                ? '승인자에게 알림이 갔습니다. 승인되면 검증된 3줄 요약이 팀에 발송됩니다.'
                : 'HEAD에 반영되어 영향 팀에 알림이 발송됩니다.'}
          </p>
          <div className="mt-5 flex flex-wrap justify-center gap-2">
            <Link
              to={approvalSent ? `/versions/${approvalSent.savedVersionId}` : '/documents'}
              className="flex h-9 cursor-pointer items-center gap-1.5 whitespace-nowrap rounded-md bg-foreground-50 px-4 text-body font-medium text-background-950 transition hover:bg-foreground-100"
            >
              검토 화면 보기 <i className="ri-arrow-right-line text-body" />
            </Link>
            <button
              type="button"
              onClick={startOver}
              className="flex h-9 cursor-pointer items-center whitespace-nowrap rounded-md border border-background-600/80 px-4 text-body text-foreground-200 transition hover:bg-background-800/60"
            >
              다른 파일 제출
            </button>
          </div>
        </section>
      )}
    </Page>
  )
}

export default SubmitPage
