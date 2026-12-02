import { useMutation, useQuery } from '@tanstack/react-query'
import { useState } from 'react'
import { Link, useLocation } from 'react-router'

import { errorMessage } from '../../api/client'
import { documentQueries, startDocumentAnalysis } from '../../api/documents'
import { projectQueries } from '../../api/project'
import {
  requestApproval,
  submissionQueries,
  type ApprovalMode,
  type ApprovalRequestBody,
  type SubmissionMode,
} from '../../api/submissions'
import { useCurrentUser } from '../../hooks/useAuth'
import AnalyzingStep from './AnalyzingStep'
import ReviewStep from './ReviewStep'
import UploadStep from './UploadStep'

const STEPS = ['업로드', '변경 분석', '영향 팀 확인', '승인 요청']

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
  const { user, project, can } = useCurrentUser()
  // 검토 화면의 "제출 수정"에서 오면 그 문서를 미리 고른다
  const location = useLocation()
  const editingDocumentId = (location.state as { documentId?: string } | null)?.documentId
  const [file, setFile] = useState<File | null>(null)
  const [mode, setMode] = useState<SubmissionMode>('existing')
  const [documentId, setDocumentId] = useState<string | null>(editingDocumentId ?? null)
  // 분석 시작 응답의 version_id (Redis 임시 ID). 분석 결과·영향 팀·승인 요청을 이 값으로 부른다
  const [versionId, setVersionId] = useState<number | null>(null)
  const [approvalSent, setApprovalSent] = useState<{ teamCount: number } | null>(null)
  const [approverId, setApproverId] = useState<number | null>(null)

  const { data: documents = [] } = useQuery(documentQueries.list(project.project_id))
  // 새 버전은 내 팀 문서에만 올릴 수 있다. 목록 응답에 팀 id 가 없어 팀 이름으로 맞춘다
  const { data: teams = [] } = useQuery(projectQueries.teams(project.project_id))
  const myTeamName = teams.find((t) => t.project_team_id === project.my_project_team_id)?.name
  const teamDocuments = myTeamName ? documents.filter((d) => d.team === myTeamName) : []
  const selectedMode = teamDocuments.length === 0 ? 'new' : mode
  const selectedDoc =
    selectedMode === 'existing'
      ? (teamDocuments.find((d) => d.id === documentId) ?? teamDocuments[0])
      : undefined

  // 승인권자 후보: PM + 우리 팀 PL (본인 제외)
  const { data: approverList } = useQuery(projectQueries.approvers(project.project_id))
  const approvers = approverList?.approvers ?? []
  const selectedApprover = approvers.find((m) => m.project_member_id === approverId) ?? approvers[0]
  // PM·PL 은 자기 승인, 승인 생략 문서는 바로 반영. 이때는 내 project_member_id 를 보낸다
  const { data: members = [] } = useQuery(projectQueries.members(project.project_id))
  const myMemberId = members.find((m) => m.user_id === user.user_id)?.project_member_id
  const approvalMode: ApprovalMode =
    selectedDoc?.approvalPolicy === 'SKIP'
      ? 'skip'
      : can.selfApprove || approverList?.self_approval
        ? 'self'
        : 'approver'
  const approverMemberId =
    approvalMode === 'approver' ? selectedApprover?.project_member_id : myMemberId

  const create = useMutation({
    mutationFn: async (target: File) => {
      if (!project.my_project_team_id) throw new Error('소속 팀이 없어 제출할 수 없습니다.')
      if (!approverMemberId) throw new Error('승인자를 선택해 주세요.')
      return startDocumentAnalysis({
        file: target,
        projectId: project.project_id,
        projectTeamId: project.my_project_team_id,
        approverMemberId,
        documentId: selectedDoc?.documentId,
        baseVersionId: selectedDoc?.headVersionId,
      })
    },
    onSuccess: (uploaded) => setVersionId(uploaded.version_id),
  })

  const { data: analysis, error: analysisError } = useQuery({
    ...documentQueries.analysis(versionId ?? 0),
    enabled: versionId != null,
  })
  const analysisDone = analysis?.status === 'COMPLETED'

  // 영향 팀 판정·3줄 요약은 분석이 끝난 뒤에 조회한다
  const impact = useQuery({
    ...submissionQueries.impact(versionId ?? 0),
    enabled: versionId != null && analysisDone,
  })

  const approval = useMutation({
    mutationFn: (body: ApprovalRequestBody) => requestApproval(versionId!, body),
    onSuccess: (_, body) => setApprovalSent({ teamCount: body.teams.length }),
  })

  const restart = () => {
    setVersionId(null)
    setApprovalSent(null)
    create.reset()
    approval.reset()
  }

  // 실패했거나 제출을 마쳤으면 파일도 비워서 업로드 영역부터 다시 시작한다
  const startOver = () => {
    restart()
    setFile(null)
  }

  const currentStep = approvalSent ? 3 : analysisDone ? 2 : versionId != null ? 1 : 0

  return (
    <div className="space-y-6 pb-16">
      <section>
        <p className="overline">{project.name} · 변경 제출</p>
        <h1 className="mt-3 text-[28px] leading-tight text-foreground-50 md:text-[34px]">
          <span className="font-semibold">변경</span>{' '}
          <span className="font-light text-foreground-200">제출</span>
        </h1>
        <p className="mt-2 max-w-2xl text-body leading-relaxed text-foreground-400">
          팀 안 작업은 원래 쓰던 도구에서 그대로 하고, 확정하려는 산출물만 여기에 한 번 올립니다.
          승인 전 제출본은 제출자·승인자·같은 팀만 볼 수 있습니다.
        </p>
      </section>

      <Stepper current={currentStep} />

      {currentStep === 0 && (
        <UploadStep
          file={file}
          mode={selectedMode}
          projectDocuments={documents}
          teamDocuments={teamDocuments}
          selectedDoc={selectedDoc}
          approvers={approvers}
          approverId={selectedApprover?.project_member_id ?? null}
          approvalMode={approvalMode}
          submitting={create.isPending}
          error={create.error?.message ?? ''}
          onFileChange={setFile}
          onModeChange={setMode}
          onDocumentChange={setDocumentId}
          onApproverChange={setApproverId}
          onStart={() => file && create.mutate(file)}
        />
      )}

      {currentStep === 1 && (
        <AnalyzingStep
          fileName={file?.name ?? ''}
          compareLabel={
            selectedDoc ? `HEAD v${selectedDoc.version}와 비교` : '새 문서 · HEAD 비교 없음'
          }
          isNewDocument={!selectedDoc}
          analysis={analysis}
          requestError={analysisError ? errorMessage(analysisError, '분석 상태를 불러오지 못했습니다.') : ''}
          onRetry={startOver}
        />
      )}

      {currentStep === 2 && analysis && (
        <ReviewStep
          analysis={analysis}
          isNewDocument={!selectedDoc}
          impact={impact.data}
          impactError={impact.isError}
          approvalMode={approvalMode}
          approverName={selectedApprover?.name ?? ''}
          submitting={approval.isPending}
          submitError={approval.error ? errorMessage(approval.error, '승인 요청을 보내지 못했습니다.') : ''}
          onBack={restart}
          onRequestApproval={(body) => approval.mutate(body)}
        />
      )}

      {currentStep === 3 && (
        <section className="panel mx-auto max-w-xl p-6 text-center md:p-8">
          <span className="mx-auto flex h-12 w-12 items-center justify-center rounded-full border border-accent-500/40 text-accent-300">
            <i className="ri-checkbox-circle-line text-xl" />
          </span>
          <h2 className="mt-4 text-heading text-foreground-50">
            승인 요청을 보냈습니다
          </h2>
          <p className="mt-1.5 text-body leading-relaxed text-foreground-400">
            {selectedDoc ? `${selectedDoc.name} v${selectedDoc.version + 1}` : file?.name} · 알림
            대상 {approvalSent?.teamCount}팀 ·{' '}
            {approvalMode === 'approver'
              ? '승인자에게 알림이 갔습니다. 승인되면 검증된 3줄 요약이 팀에 발송됩니다.'
              : 'HEAD에 반영되어 영향 팀에 알림이 발송됩니다.'}
          </p>
          <div className="mt-5 flex flex-wrap justify-center gap-2">
            <Link
              to={selectedDoc ? `/documents/${selectedDoc.id}` : '/documents'}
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
    </div>
  )
}

export default SubmitPage
