import { useMutation, useQuery } from '@tanstack/react-query'
import { useState } from 'react'
import { Link } from 'react-router'

import { errorMessage } from '../../api/client'
import { documentQueries, uploadDocument } from '../../api/documents'
import { projectQueries } from '../../api/project'
import {
  requestApproval,
  submissionQueries,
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
  const { user, project } = useCurrentUser()
  const [file, setFile] = useState<File | null>(null)
  const [mode, setMode] = useState<SubmissionMode>('existing')
  const [documentId, setDocumentId] = useState<string | null>(null)
  // 업로드 응답의 version_id. 분석 결과·승인 요청을 이 값으로 조회한다
  const [versionId, setVersionId] = useState<number | null>(null)
  const [approvalSent, setApprovalSent] = useState<{ teamCount: number } | null>(null)
  const [approverId, setApproverId] = useState<number | null>(null)

  const { data: documents = [] } = useQuery(documentQueries.list(project.project_id))
  // 새 버전은 내 팀 문서에만 올릴 수 있다
  const teamDocuments = documents.filter((d) => d.projectTeamId === project.my_project_team_id)
  const selectedMode = teamDocuments.length === 0 ? 'new' : mode
  const selectedDoc =
    selectedMode === 'existing'
      ? (teamDocuments.find((d) => d.id === documentId) ?? teamDocuments[0])
      : undefined

  // 승인권자(is_approval=Y) 중 본인 제외. 백엔드도 본인 승인을 막는다
  const { data: members = [] } = useQuery(projectQueries.members(project.project_id))
  const approvers = members.filter((m) => m.is_approval === 'Y' && m.user_id !== user.user_id)
  const selectedApprover = approvers.find((m) => m.project_member_id === approverId) ?? approvers[0]

  const create = useMutation({
    mutationFn: async (target: File) => {
      if (!project.my_project_team_id) throw new Error('소속 팀이 없어 제출할 수 없습니다.')
      if (!selectedApprover) throw new Error('승인자를 선택해 주세요.')
      if (selectedDoc && selectedDoc.headVersionId == null) {
        throw new Error('아직 승인된 버전이 없는 문서라 새 버전을 올릴 수 없습니다.')
      }
      return uploadDocument({
        file: target,
        projectId: project.project_id,
        projectTeamId: project.my_project_team_id,
        approverMemberId: selectedApprover.project_member_id,
        documentId: selectedDoc?.documentId,
        baseVersionId: selectedDoc?.headVersionId ?? undefined,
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
            대상 {approvalSent?.teamCount}팀 · 승인자에게 알림이 갔습니다. 승인되면 검증된 3줄
            요약이 팀에 발송됩니다.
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
