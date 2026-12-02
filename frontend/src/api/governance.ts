import { queryOptions } from '@tanstack/react-query'

import { request } from './client'
import type { ApprovalPolicy } from './documents'

// PM·PMO 전체 현황과 감사 로그. 백엔드 미구현 (MSW 목업)

export interface OverviewStats {
  head_documents: number
  pending_approvals: number
  avg_approval_days: number
  unread_alerts: number
  overdue_alerts: number // 2일 지나 리마인드가 간 알림
  open_change_requests: number
}

export interface TeamOverview {
  project_team_id: number
  name: string
  leader_name: string | null
  member_count: number
  document_count: number
  unread_alerts: number
}

export type DocumentState = 'HEAD' | 'PENDING_APPROVAL'

export interface TeamReadCount {
  team: string
  read: number
  total: number
}

export interface DocumentOverview {
  id: string
  name: string
  team: string
  head_version: number
  approval_policy: ApprovalPolicy
  state: DocumentState
  approver: string | null
  updated_at: string
  read_counts: TeamReadCount[] // 마지막 변경 알림의 팀별 읽음 (예: A팀 1/4)
}

// PM·PMO 가 받는 업데이트 알림 (확인 응답 필요 없음)
export interface UpdateItem {
  id: string
  doc_id: string
  doc: string
  version: string
  time: string
  kind: 'APPROVED' | 'AUTO_MINOR' | 'NEW_DOCUMENT' | 'ROLLBACK' | 'CHANGE_REQUEST'
  message: string
}

export interface ProjectOverview {
  stats: OverviewStats
  teams: TeamOverview[]
  documents: DocumentOverview[]
  updates: UpdateItem[]
}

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
  // AI 판정 기록일 때만: AI 제안과 사람이 확정한 팀의 차이 (추론 로그)
  ai: { suggested: string[]; added: string[]; removed: string[]; reason: string } | null
}

export const governanceQueries = {
  overview: (projectId: number) =>
    queryOptions({
      queryKey: ['projects', projectId, 'overview'],
      queryFn: () => request<ProjectOverview>(`/projects/${projectId}/overview`),
    }),
  auditLogs: (projectId: number) =>
    queryOptions({
      queryKey: ['projects', projectId, 'audit-logs'],
      queryFn: () => request<AuditLog[]>(`/projects/${projectId}/audit-logs`),
    }),
}
