import { infiniteQueryOptions, queryOptions } from '@tanstack/react-query'

import { request } from './client'
import type { ApprovalPolicy } from './documents'

// PM·PMO 전체 현황(GET /projects/{id}/overview)과 감사 로그(GET /projects/{id}/audit-logs)

export interface OverviewStats {
  head_documents: number
  pending_approvals: number
  avg_approval_days: number | null // 승인권자가 따로 처리한 승인·반려 평균. 처리한 건이 없으면 null
  unread_alerts: number // 아직 응답하지 않은 변경 알림
  overdue_alerts: number // 그중 2일 지나 리마인드가 간 알림
}

export interface TeamOverview {
  project_team_id: number
  name: string
  leader_names: string[]
  member_count: number
  document_count: number
  unread_alerts: number
}

export type DocumentState = 'HEAD' | 'PENDING_APPROVAL'

// 마지막 변경 알림을 받은 팀 하나의 응답 현황 (작업 필요/불필요를 누른 사람 수)
export interface TeamResponseCount {
  team: string
  responded: number
  total: number
}

export interface DocumentOverview {
  document_id: number
  name: string
  team: string
  head_version: number | null // HEAD 없는 첫 제출이면 null
  head_version_id: number | null
  approval_policy: ApprovalPolicy
  state: DocumentState
  pending_version_id: number | null
  approver: string | null
  requested_at: string | null
  updated_at: string
  read_counts: TeamResponseCount[] // 변경 알림이 나간 적 없으면 빈 배열
}

export interface ProjectOverview {
  stats: OverviewStats
  teams: TeamOverview[]
  documents: DocumentOverview[]
}

// 백엔드가 기록하는 건 SUBMISSION(업로드·승인·반려)·ACCESS(열람·다운로드). 나머지는 기록 예정
export type AuditCategory = 'SUBMISSION' | 'ACCESS' | 'RESPONSE' | 'SPECIAL' | 'AI'

// 기획서 4장 "감사 로그"에서 따로 표시하라고 한 기록
export type AuditFlag = '자기 승인' | '승인 없는 덮어쓰기' | 'PM 대행' | '자동 반영(경미)' | '롤백'

export interface AuditLog {
  id: string
  at: string
  actor: string
  category: AuditCategory
  action: string
  target: string
  detail: string
  flag: AuditFlag | null
  channel?: 'WEB' | 'MCP'
  // AI 판정 기록일 때만: AI 제안과 사람이 확정한 팀의 차이 (추론 로그)
  ai: { suggested: string[]; added: string[]; removed: string[]; reason: string } | null
}

export const AUDIT_PAGE_SIZE = 50

export interface AuditLogFilter {
  category: Extract<AuditCategory, 'SUBMISSION' | 'ACCESS'> | null
  q: string
}

export const governanceQueries = {
  overview: (projectId: number) =>
    queryOptions({
      queryKey: ['projects', projectId, 'overview'],
      queryFn: () => request<ProjectOverview>(`/projects/${projectId}/overview`),
    }),
  // 최신순. 더 보기는 마지막 id를 before_id로 넘긴다 (한 번에 AUDIT_PAGE_SIZE건)
  auditLogs: (projectId: number, filter: AuditLogFilter) =>
    infiniteQueryOptions({
      queryKey: ['projects', projectId, 'audit-logs', filter],
      queryFn: ({ pageParam }) => {
        const params = new URLSearchParams({ limit: String(AUDIT_PAGE_SIZE) })
        if (filter.category) params.set('category', filter.category)
        if (filter.q) params.set('q', filter.q)
        if (pageParam) params.set('before_id', pageParam)
        return request<AuditLog[]>(`/projects/${projectId}/audit-logs?${params}`)
      },
      initialPageParam: null as string | null,
      getNextPageParam: (last) => (last.length < AUDIT_PAGE_SIZE ? null : last[last.length - 1].id),
    }),
}
