import { queryOptions } from '@tanstack/react-query'

import { request } from './client'

// 변경 분석(파싱·HEAD 비교)은 documents.ts 의 documentQueries.analysis.
// 여기는 그다음 단계인 영향 팀 판정·승인 요청. 백엔드 미구현이라 경로는 프론트 임시 (목업과 같음)

export type SubmissionMode = 'existing' | 'new'

export interface ImpactCandidate {
  name: string
  checked: boolean
  confidence: '높음' | '보통' | '낮음'
  reason: string
}

// LLM 영향 팀 판정 + 3줄 요약 (분석 COMPLETED 뒤에 조회)
export interface ImpactSuggestion {
  summary: string[]
  impactTeams: ImpactCandidate[]
}

export interface ApprovalRequestBody {
  teams: string[]
  excludeReason: string
  summaryOverride: string
}

export function requestApproval(versionId: number, body: ApprovalRequestBody) {
  return request<void>(`/documents/versions/${versionId}/approval-request`, {
    method: 'POST',
    body: JSON.stringify(body),
  })
}

export const submissionQueries = {
  impact: (versionId: number) =>
    queryOptions({
      queryKey: ['documents', 'versions', versionId, 'impact'],
      queryFn: () => request<ImpactSuggestion>(`/documents/versions/${versionId}/impact`),
    }),
}
