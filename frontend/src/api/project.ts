import { queryOptions } from '@tanstack/react-query'

import { expect, expectArray, invalidResponse, isRecord, isStringArray, request } from './client'
import { formatDateTime } from './documents'

export type ProjectStatus = 'START' | 'END'
export type ProjectMemberRole = 'PM' | 'PL' | 'MEMBER'
export type YN = 'Y' | 'N'

export const PROJECT_STATUS_LABEL: Record<ProjectStatus, string> = {
  START: '진행 중',
  END: '종료',
}

// PM: 프로젝트를 만든 사람(팀 소속 없음), PL: 팀마다 1명 이상
export const PROJECT_ROLE_LABEL: Record<ProjectMemberRole, string> = {
  PM: 'PM',
  PL: 'PL',
  MEMBER: '멤버',
}

export const formatDate = (iso: string) => iso.slice(0, 10).replaceAll('-', '.')

// backend/app/projects/schemas.py
export interface Project {
  project_id: number
  name: string
  status: ProjectStatus
  created_at: string
  my_role: ProjectMemberRole
}

export interface ProjectDetail extends Project {
  updated_at: string
  my_project_team_id: number | null
}

export interface ProjectTeamPL {
  user_id: number
  name: string
}

// 팀 설명·키워드는 영향 팀 판정의 근거. 팀의 PL 은 여러 명일 수 있다
export interface ProjectTeam {
  project_team_id: number
  project_id: number
  name: string
  description: string | null
  keywords: string[]
  pls: ProjectTeamPL[]
  member_count: number
}

// 팀 없는 PM 은 project_team_id 가 null
export interface ProjectMember {
  project_member_id: number
  project_team_id: number | null
  user_id: number
  name: string
  email: string
  role: ProjectMemberRole
}

// 승인권자 후보: 내 팀 PL + PM. 승인 요청의 to_user_id 에는 project_member_id 를 보낸다
export interface Approver {
  project_member_id: number
  project_team_id: number | null
  user_id: number
  name: string
  email: string
  is_pm: boolean
}

// PM·PL 본인 제출은 자기 승인이라 self_approval=true, approvers 는 빈 배열
export interface ApproverList {
  self_approval: boolean
  approvers: Approver[]
}

// PM 은 부여할 수 없다. PL 이면 승인권자
export type AssignableRole = Exclude<ProjectMemberRole, 'PM'>

export interface ProjectMemberCreateItem {
  user_id: number
  project_team_id: number
  role: AssignableRole
}

// 백엔드 미구현 (MSW 목업)
export interface ProjectMetric {
  key: 'headDocuments' | 'pendingApprovals' | 'unreadAlerts' | 'confirmRate'
  label: string
  value: string
  unit: string
  hint: string
}

// GET /documents/approval-request/{project_id} 한 줄 = backend PendingApprovalRequest
// (내가 승인권자로 지정된 승인 대기 건)
export interface PendingApprovalResponse {
  approval_id: number
  version_id: number
  name: string
  version_number: number | null // 승인 때 정해져 대기 중에는 null
  submitter: string
  team: string
  requested_at: string
  is_self_approval: YN
}

// 화면용
export interface PendingApproval {
  id: string
  versionId: number // 승인 화면은 /versions/:versionId 로 연다
  doc: string
  version: string
  submitter: string
  team: string
  time: string
}

function toPendingApproval(row: PendingApprovalResponse): PendingApproval {
  return {
    id: String(row.approval_id),
    versionId: row.version_id,
    doc: row.name,
    version: row.version_number != null ? `v${row.version_number}` : '',
    submitter: row.submitter,
    team: row.team,
    time: formatDateTime(row.requested_at),
  }
}

// 알림처럼 여러 프로젝트가 섞인 목록에 붙일 이름. 내 프로젝트 목록에 없으면 빈 값
export function projectNameOf(projects: Project[], projectId: number) {
  return projects.find((p) => p.project_id === projectId)?.name ?? ''
}

function isProject(value: unknown): value is Project {
  return isRecord(value) && typeof value.project_id === 'number' && typeof value.name === 'string' &&
    (value.status === 'START' || value.status === 'END') && typeof value.created_at === 'string' &&
    (value.my_role === 'PM' || value.my_role === 'PL' || value.my_role === 'MEMBER')
}

function isProjectDetail(value: unknown): value is ProjectDetail {
  return isRecord(value) && isProject(value) && typeof value.updated_at === 'string' &&
    (value.my_project_team_id == null || typeof value.my_project_team_id === 'number')
}

function isProjectTeam(value: unknown): value is ProjectTeam {
  return isRecord(value) && typeof value.project_team_id === 'number' && typeof value.project_id === 'number' &&
    typeof value.name === 'string' && isStringArray(value.keywords) && typeof value.member_count === 'number' &&
    Array.isArray(value.pls) && value.pls.every((pl) => isRecord(pl) && typeof pl.user_id === 'number' && typeof pl.name === 'string')
}

function isProjectMember(value: unknown): value is ProjectMember {
  return isRecord(value) && typeof value.project_member_id === 'number' && typeof value.user_id === 'number' &&
    typeof value.name === 'string' && typeof value.email === 'string' &&
    (value.role === 'PM' || value.role === 'PL' || value.role === 'MEMBER')
}

function isApproverList(value: unknown): value is ApproverList {
  return isRecord(value) && typeof value.self_approval === 'boolean' && Array.isArray(value.approvers) &&
    value.approvers.every((candidate) => isRecord(candidate) && typeof candidate.project_member_id === 'number' &&
      typeof candidate.user_id === 'number' && typeof candidate.name === 'string' && typeof candidate.email === 'string' && typeof candidate.is_pm === 'boolean')
}

async function listField<T>(path: string, field: string, guard: (value: unknown) => value is T) {
  const data = await request<unknown>(path)
  if (!isRecord(data)) throw invalidResponse()
  return expectArray(data[field], guard)
}

// 프로젝트·팀 정보는 자주 바뀌지 않아 화면 이동마다 다시 받지 않는다
const PROJECT_STALE_TIME = 5 * 60 * 1000

export const projectQueries = {
  list: () =>
    queryOptions({
      queryKey: ['projects'],
      queryFn: async () => ({ projects: await listField('/projects', 'projects', isProject) }),
      staleTime: PROJECT_STALE_TIME,
      select: (data) => data.projects,
    }),
  detail: (projectId: number) =>
    queryOptions({
      queryKey: ['projects', projectId],
      queryFn: async () => expect(await request<unknown>(`/projects/${projectId}`), isProjectDetail),
      staleTime: PROJECT_STALE_TIME,
    }),
  teams: (projectId: number) =>
    queryOptions({
      queryKey: ['projects', projectId, 'teams'],
      queryFn: async () => ({ teams: await listField(`/projects/${projectId}/teams`, 'teams', isProjectTeam) }),
      staleTime: PROJECT_STALE_TIME,
      select: (data) => data.teams,
    }),
  members: (projectId: number) =>
    queryOptions({
      queryKey: ['projects', projectId, 'members'],
      queryFn: async () => ({ members: await listField(`/projects/${projectId}/members`, 'members', isProjectMember) }),
      select: (data) => data.members,
    }),
  approvers: (projectId: number) =>
    queryOptions({
      queryKey: ['projects', projectId, 'approvers'],
      queryFn: async () => expect(await request<unknown>(`/projects/${projectId}/approvers`), isApproverList),
    }),
  metrics: (projectId: number) =>
    queryOptions({
      queryKey: ['projects', projectId, 'metrics'],
      queryFn: () => request<ProjectMetric[]>(`/projects/${projectId}/metrics`),
    }),
  pendingApprovals: (projectId: number) =>
    queryOptions({
      queryKey: ['projects', projectId, 'approvals', 'pending'],
      queryFn: async () => {
        const rows = await request<PendingApprovalResponse[]>(`/documents/approval-request/${projectId}`)
        return rows.map(toPendingApproval)
      },
      enabled: projectId > 0,
    }),
}

// 프로젝트 생성: MANAGER·ADMIN 만 가능, 만든 사람이 PM
export function createProject(name: string) {
  return request<Omit<Project, 'my_role'>>('/projects', {
    method: 'POST',
    body: JSON.stringify({ name }),
  })
}

// 멤버 일괄 추가: PM 은 모든 팀, PL 은 자기 팀에 PL·멤버 추가
export function addProjectMembers(projectId: number, members: ProjectMemberCreateItem[]) {
  return request<{ members: unknown[] }>(`/projects/${projectId}/members`, {
    method: 'POST',
    body: JSON.stringify({ members }),
  })
}

// PL 권한 부여·해제: PM 은 모든 팀, PL 은 자기 팀 멤버. 팀의 마지막 PL 은 해제할 수 없다
export function updateProjectMember(
  projectId: number,
  projectMemberId: number,
  role: AssignableRole,
) {
  return request<ProjectMember>(`/projects/${projectId}/members/${projectMemberId}`, {
    method: 'PATCH',
    body: JSON.stringify({ role }),
  })
}

// 프로젝트 수정: PM 만 가능, 보낸 항목만 변경 (END 면 초대·멤버 추가가 막히고 START 로 재개)
export function updateProject(
  projectId: number,
  body: { name?: string; status?: ProjectStatus },
) {
  return request<ProjectDetail>(`/projects/${projectId}`, {
    method: 'PATCH',
    body: JSON.stringify(body),
  })
}

// PM 재지정: 현재 PM 또는 회사 ADMIN. 새 PM 은 팀에서 빠지고, 기존 PM 은 프로젝트에서 제외된다
export function updateProjectPM(projectId: number, userId: number) {
  return request<ProjectMember>(`/projects/${projectId}/pm`, {
    method: 'PUT',
    body: JSON.stringify({ user_id: userId }),
  })
}

// 팀 정보 수정: PM 또는 그 팀 PL. 보낸 항목만 변경, 키워드는 보낸 목록으로 통째로 교체
export interface ProjectTeamUpdate {
  name?: string
  description?: string | null
  keywords?: string[]
}

export function updateProjectTeam(projectId: number, teamId: number, body: ProjectTeamUpdate) {
  return request<ProjectTeam>(`/projects/${projectId}/teams/${teamId}`, {
    method: 'PATCH',
    body: JSON.stringify(body),
  })
}

// 팀 삭제: PM 만. 팀의 PL·멤버도 프로젝트에서 빠지고, 대기 중 멤버 초대는 취소된다
export function deleteProjectTeam(projectId: number, teamId: number) {
  return request<void>(`/projects/${projectId}/teams/${teamId}`, { method: 'DELETE' })
}

// 멤버 삭제: PM 은 모든 팀, PL 은 자기 팀. PM 과 팀의 마지막 PL 은 삭제할 수 없다
export function deleteProjectMember(projectId: number, projectMemberId: number) {
  return request<void>(`/projects/${projectId}/members/${projectMemberId}`, { method: 'DELETE' })
}

// ---- 초대. 기획서 4장 "팀 구성": PM은 PL만 초대하고, PL이 팀을 만들면서 팀원을 초대한다

export type InvitationKind = 'PL' | 'MEMBER'
export type InvitationStatus = 'PENDING' | 'ACCEPTED'

export interface Invitation {
  invitation_id: number
  kind: InvitationKind // PL 초대는 수락할 때 팀을 만들고, 멤버 초대는 그 팀에 바로 들어간다
  status: InvitationStatus
  project_id: number
  project_name: string
  project_team_id: number | null // PL 초대는 수락해서 팀을 만든 뒤에만
  team_name: string | null
  invited_by: string
  invitee_user_id: number
  invitee_name: string
  created_at: string
  // 내가 받은 PL 초대에만 채워진다: 팀원으로 초대할 수 없는 사람 (프로젝트 멤버, 초대 대기 중인 사람)
  excluded_user_ids: number[]
}

// 키워드는 1개 이상 필수, 팀원에게는 멤버 초대가 간다
export interface TeamCreateFromInvitation {
  name: string
  description: string
  keywords: string[]
  member_user_ids: number[]
}

export const invitationQueries = {
  mine: () =>
    queryOptions({
      queryKey: ['invitations', 'mine'],
      queryFn: () => request<Invitation[]>('/invitations'),
    }),
  // PM 은 프로젝트의 모든 초대, PL 은 자기 팀 멤버 초대만 받는다
  ofProject: (projectId: number) =>
    queryOptions({
      queryKey: ['projects', projectId, 'invitations'],
      queryFn: () => request<Invitation[]>(`/projects/${projectId}/invitations`),
    }),
}

// PL 초대: PM만 가능, 초대 메일도 발송
export function invitePLs(projectId: number, userIds: number[]) {
  return request<Invitation[]>(`/projects/${projectId}/invitations`, {
    method: 'POST',
    body: JSON.stringify({ user_ids: userIds }),
  })
}

// PL 초대 수락 = 팀 생성 (멤버에게는 초대가 간다)
export function acceptPLInvitation(invitationId: number, body: TeamCreateFromInvitation) {
  return request<ProjectTeam>(`/invitations/${invitationId}/accept`, {
    method: 'POST',
    body: JSON.stringify(body),
  })
}

// 멤버 초대 수락 = 그 팀에 참여
export function acceptMemberInvitation(invitationId: number) {
  return request<ProjectTeam>(`/invitations/${invitationId}/accept`, { method: 'POST' })
}

// 초대 거절: 초대받은 본인, 대기 중 초대만
export function declineInvitation(invitationId: number) {
  return request<void>(`/invitations/${invitationId}`, { method: 'DELETE' })
}

// 초대 취소: PM 은 모든 초대, PL 은 자기 팀 멤버 초대만 (대기 중 초대만)
export function cancelInvitation(projectId: number, invitationId: number) {
  return request<void>(`/projects/${projectId}/invitations/${invitationId}`, { method: 'DELETE' })
}
