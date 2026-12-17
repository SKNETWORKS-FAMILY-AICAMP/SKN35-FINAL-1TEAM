import { queryOptions } from '@tanstack/react-query'

import { request } from './client'

// 변경 분석(파싱·HEAD 비교)은 documents.ts 의 documentQueries.analysis.
// 여기는 그다음 단계인 영향 팀 판정·승인 요청. versionId 는 분석 시작 응답의 Redis 임시 ID

export type SubmissionMode = 'existing' | 'new'

// approver: 승인권자 1명 선택 / self: PM·PL 자기 승인 / skip: 승인 생략 문서 (기획서 4-2)
// minor: 분석 결과 경미한 변경 → 승인·영향 팀 알림 없이 바로 반영 (서버가 분석 결과로 다시 판단한다)
export type ApprovalMode = 'approver' | 'self' | 'skip' | 'minor'

export interface ImpactCandidate {
  name: string
  checked: boolean
  confidence: '높음' | '보통' | '낮음' | null // 판정 실패(teamsError)로 AI가 판정하지 않은 팀은 null
  reason: string
}

// 판정 실패 종류. failed: 다시 시도 가능 / not_configured: LLM 미설정이라 다시 해도 같다
export type ImpactJudgeError = 'failed' | 'not_configured'

// LLM 영향 팀 판정 + 3줄 요약 (분석 COMPLETED 뒤에 조회) = backend DocumentImpactResult
// 워커가 요약(몇 초)과 판정(~30초)을 따로 채운다. 보통 요약이 먼저 온다
export interface ImpactSuggestion {
  summary: string[]
  summaryReady: boolean
  impactTeams: ImpactCandidate[]
  teamsReady: boolean
  // 실패면 impactTeams 는 후보 팀(체크 해제·확신도 없음)이다. 제출자가 직접 고르거나 다시 시도한다
  teamsError?: ImpactJudgeError | null
  placeholder: boolean // 둘 중 하나라도 안 끝났으면 true (그동안 계속 조회)
}

export interface ApprovalRequestBody {
  teams: string[]
  excludeReason: string
  summaryOverride: string
  confirmNoImpact?: boolean // 판정 실패 + 팀 0개일 때 '영향 팀 없음'을 직접 확인했다는 표시
}

// backend ApprovalRequestResponse: 이때 DB 에 문서 버전·승인 요청이 처음 생긴다
export interface ApprovalRequestResponse {
  analysis_version_id: number
  document_id: number
  version_id: number // 실제 DB version_id
  approval_id: number
  version_number: number | null
  status: 'PENDING' | 'APPROVED' | 'REJECTED'
  approval_mode: 'SKIP' | 'SELF' | 'NORMAL' | 'MINOR'
}

export function requestApproval(versionId: number, body: ApprovalRequestBody) {
  return request<ApprovalRequestResponse>(`/documents/approval-request/${versionId}`, {
    method: 'POST',
    body: JSON.stringify(body),
  })
}

// 실패한 영향 팀 판정을 다시 등록한다 (제출자 본인, 승인 요청 전, 2번까지). 응답은 판정 중 상태
export function retryImpactJudgment(versionId: number) {
  return request<ImpactSuggestion>(`/documents/document-analysis/impact/${versionId}/retry`, {
    method: 'POST',
  })
}

const IMPACT_POLL_MS = 2000

export const submissionQueries = {
  impact: (versionId: number) =>
    queryOptions({
      queryKey: ['documents', 'versions', versionId, 'impact'],
      queryFn: () => request<ImpactSuggestion>(`/documents/document-analysis/impact/${versionId}`),
      // 워커가 분석 뒤에 판정·요약을 채운다. 채우기 전(placeholder)에는 다시 조회한다
      refetchInterval: (query) => (query.state.data?.placeholder === false ? false : IMPACT_POLL_MS),
    }),
}
