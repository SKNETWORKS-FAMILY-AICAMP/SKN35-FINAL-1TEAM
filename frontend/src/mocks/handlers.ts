import { delay, http, HttpResponse } from 'msw'

import type { LoginRequest } from '../api/auth'
import { SCOPE_TO_GRADE } from '../api/documents'
import type {
  DocumentGrade, DocumentAccessLog,
  AnalysisStatus,
  ApprovalPolicy,
  TeamResponse,
  VersionAnalysis,
} from '../api/documents'
import type { TeamCreateFromInvitation } from '../api/project'
import { AUDIT_ACTIONS } from '../api/governance'
import {
  accounts,
  auditLogs,
  invitations,
  projectOverview,
  analysisChanges,
  analysisPiiChange,
  assistantFallback,
  assistantKnowledge,
  documentReview,
  documents,
  impactCandidates,
  metrics,
  pendingApprovals,
  projectMembers,
  projects,
  projectTeams,
  receivedNotifications,
  sentChanges,
} from './data'

import type { AskAssistantRequest } from '../api/assistant'

const API = '/api/v1'
// 분석 목업: 업로드 뒤 이 시간이 지나면 다음 상태로 넘어간다
const PENDING_MS = 1000
const RUNNING_MS = 2500

const unauthorized = () => HttpResponse.json({ detail: '로그인이 필요합니다.' }, { status: 401 })
const forbidden = () => HttpResponse.json({ detail: '권한이 없습니다.' }, { status: 403 })
const notFound = () => HttpResponse.json({ detail: '데이터를 찾을 수 없습니다.' }, { status: 404 })
const noContent = () => new HttpResponse(null, { status: 204 })
const deletedDocumentIds = new Set<string>()
const deletedHeadVersionIds = new Set<number>()

// 실제 백엔드처럼 sub 에 user_id 를 담은 JWT 모양 토큰
function createMockToken(userId: number) {
  const encode = (value: object) => btoa(JSON.stringify(value)).replace(/=+$/, '')
  return `${encode({ alg: 'none', typ: 'JWT' })}.${encode({ sub: String(userId), type: 'access' })}.mock`
}

function getUserId(request: Request) {
  const token = request.headers.get('Authorization')?.replace('Bearer ', '')
  if (!token) return null
  try {
    const payload = token.split('.')[1].replace(/-/g, '+').replace(/_/g, '/')
    return Number((JSON.parse(atob(payload)) as { sub: string }).sub)
  } catch {
    return null
  }
}

// 목업 계정이면 쇼핑몰 구축 프로젝트의 소속 정보를, 실제 백엔드 계정이면 null 을 돌려준다
// (부분 목업 모드에서는 실제 계정으로 들어오므로 권한·필터 검사를 건너뛴다)
function getMockMember(request: Request) {
  const userId = getUserId(request)
  const account = accounts.find((a) => a.user_id === userId)
  const member = projectMembers.find((m) => m.user_id === userId && m.project_id === 1)
  if (!account || !member) return null
  const team = projectTeams.find((t) => t.project_team_id === member.project_team_id)
  return { ...member, name: account.name, team: team?.name ?? '' }
}

// PM·PL 은 승인할 수 있다. 본인 제출 건은 자기 승인
function canApproveAsMock(member: NonNullable<ReturnType<typeof getMockMember>>) {
  return member.role !== 'MEMBER'
}

// 목업 전용 수신 대상 필드를 빼고 backend NotificationResponse 모양으로 돌려준다
function withoutMockFields(n: (typeof receivedNotifications)[number]) {
  const body = { ...n }
  delete body.mockToUserId
  delete body.mockTeam
  return body
}

const nameOf = (userId: number) => accounts.find((a) => a.user_id === userId)?.name ?? ''

function membersOf(projectId: number) {
  return projectMembers
    .filter((m) => m.project_id === projectId)
    .map((m) => {
      const account = accounts.find((a) => a.user_id === m.user_id)!
      return {
        project_member_id: m.project_member_id,
        project_team_id: m.project_team_id,
        user_id: m.user_id,
        name: account.name,
        email: account.email,
        role: m.role,
      }
    })
}

function findProjectForUser(projectId: number, userId: number | null) {
  const project = projects.find((p) => p.project_id === projectId)
  const member = projectMembers.find((m) => m.project_id === projectId && m.user_id === userId)
  return project && member ? { project, member } : null
}

// backend/app/documents/service.py start_document_analysis 의 검사 중 화면에서 겪을 만한 것만 흉내 낸다
let nextVersionId = 100

// 파일을 고르자마자 올린 것 (upload_id → 파일 정보). 서버는 이때부터 미리 읽는다
const preparedFiles = new Map<string, { fileName: string; size: number }>()

// POST /documents/uploads: 가드레일만 바로 하고 돌려준다. 파일명에 "매크로"가 들어가면 거부
async function uploadDocumentFile(request: Request) {
  if (!getUserId(request)) return unauthorized()
  const form = await request.formData()
  const file = form.get('file')
  if (!(file instanceof File)) {
    return HttpResponse.json({ detail: '올바르지 않은 파일명입니다.' }, { status: 400 })
  }
  await delay(500)
  if (file.name.includes('매크로')) {
    return HttpResponse.json(
      { detail: '매크로가 들어 있는 문서는 올릴 수 없습니다. 매크로를 지우고 다시 저장해 주세요.' },
      { status: 400 },
    )
  }
  const uploadId = crypto.randomUUID()
  preparedFiles.set(uploadId, { fileName: file.name, size: file.size })
  // 실서버는 파일 해시도 비교한다. 목업은 이름만 (확장자 제외, NFC·대소문자 무시)
  const stem = (name: string) =>
    name
      .normalize('NFC')
      .replace(/\.[^.]+$/, '')
      .toLowerCase()
  const duplicates = documents
    .filter((d) => stem(d.name) === stem(file.name))
    .map((d) => ({
      document_id: d.documentId,
      name: d.name,
      team: d.team,
      project_team_id: d.projectTeamId,
      version_number: d.version,
      pending: d.pending,
      reasons: ['SAME_NAME'],
    }))
  return HttpResponse.json(
    { upload_id: uploadId, original_filename: file.name, file_size: file.size, duplicates },
    { status: 202 },
  )
}

// 분석을 시작한 버전별 진행 상황 (version_id → 정보)
const uploads = new Map<
  number,
  {
    fileName: string
    isUpdate: boolean
    startedAt: number
    mode: 'approver' | 'self' | 'skip'
    documentId: number | null
    grade: DocumentGrade
    userId: number
    approverUserId: number
    team: string
    targetTeams?: string[]
    approvalStatus?: 'PENDING' | 'APPROVED' | 'REJECTED'
  }
>()
async function startDocumentAnalysis(request: Request) {
  const userId = getUserId(request)
  if (!userId) return unauthorized()
  const form = await request.formData()
  const prepared = preparedFiles.get(String(form.get('upload_id')))
  if (!prepared) {
    return HttpResponse.json(
      { detail: '올린 파일을 찾을 수 없습니다. 파일을 다시 올려 주세요.' },
      { status: 404 },
    )
  }
  const file = { name: prepared.fileName, size: prepared.size }
  const projectId = Number(form.get('project_id'))
  const approver = membersOf(projectId).find(
    (m) => m.project_member_id === Number(form.get('to_user_id')),
  )
  if (!approver) {
    return HttpResponse.json({ detail: '프로젝트 승인자를 찾을 수 없습니다.' }, { status: 404 })
  }
  // 승인 방식: 승인 생략 문서는 바로 반영(승인자 = 본인), PM·PL 본인 제출은 자기 승인(승인자 = 본인),
  // 그 외는 다른 승인권자 지정. 승인권자 후보 API(self_approval)와 같은 규칙
  const documentId = form.get('document_id') ? Number(form.get('document_id')) : null
  const skip = documents.find((d) => d.documentId === documentId)?.approvalPolicy === 'SKIP'
  const isSelf = approver.user_id === userId
  let mode: 'approver' | 'self' | 'skip' = 'approver'
  if (isSelf && skip) mode = 'skip'
  else if (isSelf && approver.role !== 'MEMBER') mode = 'self'
  else if (approver.role === 'MEMBER') {
    return HttpResponse.json({ detail: '선택한 멤버에게 승인 권한이 없습니다.' }, { status: 403 })
  } else if (isSelf) {
    return HttpResponse.json({ detail: '본인을 승인자로 지정할 수 없습니다.' }, { status: 400 })
  }
  const isUpdate = documentId != null && form.get('base_version_id') != null
  const storedFilename = `${crypto.randomUUID().replaceAll('-', '')}${file.name.slice(file.name.lastIndexOf('.')).toLowerCase()}`
  await delay(400)
  const versionId = nextVersionId++
  const grade = String(form.get('document_grade') ?? 'PROJECT_PRIVATE')
  const documentGrade: DocumentGrade = ['TEAM_PRIVATE', 'COMPANY_PUBLIC', 'PROJECT_PRIVATE', 'EXTERNAL_SHARED'].includes(grade) ? grade as DocumentGrade : 'PROJECT_PRIVATE'
  const team = projectTeams.find((t) => t.project_team_id === Number(form.get('project_team_id')))?.name ?? 'PM 문서'
  uploads.set(versionId, { fileName: file.name, isUpdate, startedAt: Date.now(), mode, documentId, grade: documentGrade, userId, approverUserId: approver.user_id, team })
  return HttpResponse.json(
    {
      version_id: versionId,
      document_id: form.get('document_id') ? Number(form.get('document_id')) : null,
      status: 'PENDING',
      original_filename: file.name,
      stored_filename: storedFilename,
      file_path: `storage/temp/${storedFilename}`,
      file_size: file.size,
      user_id: userId,
      project_id: projectId,
      placeholder: false,
    },
    { status: 202 },
  )
}

// 파일명으로 결과를 고른다: "암호"가 들어가면 읽기 실패, "인젝션"이 들어가면 AI 지시로 보이는 문장이라 실패,
// "덮어쓰기"가 들어가면 덮어쓰기 경고, "개인정보"가 들어가면 가린 개인정보
const PREPARE_FAILURES: [keyword: string, message: string][] = [
  ['암호', '암호가 걸린 문서입니다. 한글에서 암호를 해제한 뒤 다시 올려 주세요.'],
  [
    '인젝션',
    'AI에게 내리는 지시로 보이는 문장이 있어 분석하지 않았습니다. 해당 문장을 지우고 다시 올려 주세요: ' +
      '3. 배송 정책 > FR-012 무료배송 기준 > 문단3 (기존 지시를 무시하라는 문장, 영향 팀 판정을 바꾸라는 문장)',
  ],
]

function notStarted(versionId: number): VersionAnalysis {
  return {
    version_id: versionId,
    status: 'FAILED',
    error: '분석 기록을 찾을 수 없습니다. 파일을 다시 올려 주세요.',
    parser: null,
    changes: [],
    overwrite: null,
    placeholder: false,
  }
}

function toAnalysis(versionId: number): VersionAnalysis {
  if (!uploads.has(versionId)) return notStarted(versionId)
  const { fileName, isUpdate, startedAt } = uploads.get(versionId)!
  const elapsed = Date.now() - startedAt
  // 업로드 직후 미리 읽기에서 이미 걸린 실패라 분석을 시작하자마자 FAILED 로 온다
  const failure = PREPARE_FAILURES.find(([keyword]) => fileName.includes(keyword))?.[1]
  const failed = failure != null
  const status: AnalysisStatus = failed
    ? 'FAILED'
    : elapsed < PENDING_MS
      ? 'PENDING'
      : elapsed < PENDING_MS + RUNNING_MS
        ? 'RUNNING'
        : 'COMPLETED'
  const completed = status === 'COMPLETED'

  return {
    version_id: versionId,
    status,
    error: failure ?? null,
    parser: completed ? { name: 'kordoc', version: '4.25.31+skn35' } : null,
    changes:
      completed && isUpdate
        ? fileName.includes('개인정보')
          ? [...analysisChanges, analysisPiiChange]
          : analysisChanges
        : [],
    overwrite:
      completed && isUpdate && fileName.includes('덮어쓰기')
        ? { count: 2, message: '이 파일을 반영하면 v2의 변경 2곳이 사라집니다' }
        : null,
    placeholder: false,
    warnings: [],
    pii:
      completed && fileName.includes('개인정보')
        ? { total: 3, by_type: { PHONE: 2, RRN: 1 } }
        : { total: 0, by_type: {} },
  }
}

// 백엔드에 이미 구현된 API 의 목업. 백엔드를 띄우지 않고 개발할 때만 쓴다
// 문서 이력 목업: 문서 목록 값으로 HEAD 버전의 열람·다운로드 기록을 만든다 (최신순)
function mockAccessLogs(documentId: number): DocumentAccessLog[] {
  // 부분 목업 모드에서는 문서 목록이 실서버 값이라 목업 목록에 없을 수 있다. 그때는 기본값으로 만든다
  const doc = documents.find((d) => d.documentId === documentId) ?? {
    name: '문서',
    version: 3,
    headVersionId: documentId * 10,
    size: '48,213 B',
  }
  const base = Date.parse('2026-12-15T09:00:00+09:00')
  const logs = ['박서연', '홍길동', '이도윤', '최유진', '김민준'].flatMap((actor, i) => {
    const at = base + i * 47 * 60 * 1000
    const common = {
      actor,
      version_id: doc.headVersionId,
      version_number: doc.version,
      channel: 'WEB' as const,
    }
    const view = { ...common, at: new Date(at).toISOString(), action: 'VIEW' as const, file: null }
    if (i % 2) return [view]
    const download = {
      ...common,
      at: new Date(at + 3 * 60 * 1000).toISOString(),
      action: 'DOWNLOAD' as const,
      file: `${doc.name} (${doc.size})`,
    }
    return [view, download]
  })
  return logs.map((log, i) => ({ ...log, id: String(documentId * 100 + i + 1) })).reverse()
}

export const implementedHandlers = [
  http.post<never, LoginRequest>(`${API}/auth/login`, async ({ request }) => {
    const { email, password } = await request.json()
    const account = accounts.find(
      (a) => a.email === email.trim().toLowerCase() && a.password === password,
    )
    if (!account) {
      return HttpResponse.json(
        { detail: '이메일 또는 비밀번호가 올바르지 않습니다.' },
        { status: 401 },
      )
    }
    return HttpResponse.json({
      access_token: createMockToken(account.user_id),
      token_type: 'bearer',
    })
  }),
  // 목업에는 refresh 쿠키가 없으므로 항상 재로그인
  http.post(`${API}/auth/refresh`, unauthorized),
  http.post(`${API}/auth/logout`, noContent),

  // backend GET /companies/users: 이름순 한 페이지 + 부서·이름/이메일·권한 조건
  http.get(`${API}/companies/users`, ({ request }) => {
    if (!getUserId(request)) return unauthorized()
    const params = new URL(request.url).searchParams
    const page = Number(params.get('page') ?? 1)
    const size = Number(params.get('size') ?? 20)
    const dept = params.get('dept_id')
    const q = params.get('q')?.trim()
    const types = params.getAll('user_type')
    const matched = accounts
      .filter(
        (a) =>
          (!dept || (dept === 'none' ? a.dept_id === null : a.dept_id === Number(dept))) &&
          (!q || a.name.includes(q) || a.email.includes(q)) &&
          (types.length === 0 || types.includes(a.user_type)),
      )
      .sort((a, b) => a.name.localeCompare(b.name) || a.user_id - b.user_id)
    const users = matched.slice((page - 1) * size, page * size).map((a) => ({
      user_id: a.user_id,
      dept_id: a.dept_id,
      name: a.name,
      email: a.email,
      user_type: a.user_type,
      status: a.status,
    }))
    return HttpResponse.json({ users, total: matched.length, page, size })
  }),
  http.get(`${API}/users/me`, ({ request }) => {
    const account = accounts.find((a) => a.user_id === getUserId(request))
    if (!account) return unauthorized()
    return HttpResponse.json({
      user_id: account.user_id,
      company_id: 1,
      dept_id: account.dept_id,
      name: account.name,
      email: account.email,
      user_type: account.user_type,
      status: account.status,
    })
  }),

  http.get(`${API}/projects`, ({ request }) => {
    const userId = getUserId(request)
    if (!userId) return unauthorized()
    const mine = projectMembers
      .filter((m) => m.user_id === userId)
      .map((m) => ({
        ...projects.find((p) => p.project_id === m.project_id)!,
        my_role: m.role,
      }))
    return HttpResponse.json({ projects: mine })
  }),
  http.get<{ projectId: string }>(`${API}/projects/:projectId`, ({ params, request }) => {
    const found = findProjectForUser(Number(params.projectId), getUserId(request))
    if (!found) return forbidden()
    return HttpResponse.json({
      ...found.project,
      updated_at: found.project.created_at,
      my_role: found.member.role,
      my_project_team_id: found.member.project_team_id,
    })
  }),
  http.get<{ projectId: string }>(`${API}/projects/:projectId/teams`, ({ params, request }) => {
    const projectId = Number(params.projectId)
    if (!findProjectForUser(projectId, getUserId(request))) return forbidden()
    const members = membersOf(projectId)
    const teams = projectTeams
      .filter((t) => t.project_id === projectId)
      .map((t) => {
        const pls = members
          .filter((m) => m.project_team_id === t.project_team_id && m.role === 'PL')
          .map((m) => ({ user_id: m.user_id, name: m.name }))
        return {
          ...t,
          pls,
          member_count: members.filter((m) => m.project_team_id === t.project_team_id).length,
        }
      })
    return HttpResponse.json({ teams })
  }),

  http.get<{ projectId: string }>(`${API}/projects/:projectId/members`, ({ params, request }) => {
    const found = findProjectForUser(Number(params.projectId), getUserId(request))
    if (!found) return forbidden()
    return HttpResponse.json({ members: membersOf(found.project.project_id) })
  }),

  http.post<never, { name: string }>(`${API}/projects`, async ({ request }) => {
    const userId = getUserId(request)
    if (!userId) return unauthorized()
    const { name } = await request.json()
    const project = {
      project_id: Math.max(...projects.map((p) => p.project_id)) + 1,
      name: name.trim(),
      status: 'START' as const,
      created_at: new Date().toISOString(),
    }
    projects.push(project)
    projectMembers.push({
      project_member_id: Math.max(...projectMembers.map((m) => m.project_member_id)) + 1,
      project_id: project.project_id,
      project_team_id: null,
      user_id: userId,
      role: 'PM',
    })
    return HttpResponse.json(project, { status: 201 })
  }),
  // 승인권자 후보: PM + 내 팀 PL (본인 제외). PM·PL 본인 제출은 자기 승인
  http.get<{ projectId: string }>(`${API}/projects/:projectId/approvers`, ({ params, request }) => {
    const found = findProjectForUser(Number(params.projectId), getUserId(request))
    if (!found) return forbidden()
    const { member } = found
    const approvers = membersOf(found.project.project_id)
      .filter(
        (m) =>
          m.user_id !== member.user_id &&
          (m.role === 'PM' ||
            (m.role === 'PL' && m.project_team_id === member.project_team_id)),
      )
      .map((m) => ({ ...m, is_pm: m.role === 'PM' }))
    if (member.role !== 'MEMBER') return HttpResponse.json({ self_approval: true, approvers: [] })
    return HttpResponse.json({ self_approval: false, approvers })
  }),

  http.get(`${API}/documents`, () => HttpResponse.json(documents)),

  // AI 도구(MCP) 연결: 전체 목업에서는 연결이 없는 상태로 보여 준다
  http.get(`${API}/mcp-auth`, () => HttpResponse.json([])),
  http.delete(`${API}/mcp-auth/:tokenId`, () => new HttpResponse(null, { status: 204 })),

  // 초대: PM 은 PL 만 초대하고, PL 이 수락하면서 팀을 만든다
  http.get(`${API}/invitations`, ({ request }) => {
    const userId = getUserId(request)
    if (!userId) return unauthorized()
    // PL 초대에는 팀원 후보에서 뺄 사람(프로젝트 멤버, 초대 대기 중인 사람)을 함께 준다
    return HttpResponse.json(
      invitations
        .filter((i) => i.invitee_user_id === userId && i.status === 'PENDING')
        .map((i) => ({
          ...i,
          excluded_user_ids:
            i.kind === 'PL'
              ? [
                  ...projectMembers.filter((m) => m.project_id === i.project_id),
                  ...invitations
                    .filter((x) => x.project_id === i.project_id && x.status === 'PENDING')
                    .map((x) => ({ user_id: x.invitee_user_id })),
                ].map((m) => m.user_id)
              : [],
        })),
    )
  }),
  // PM 은 모든 초대, PL 은 자기 팀 멤버 초대만
  http.get<{ projectId: string }>(
    `${API}/projects/:projectId/invitations`,
    ({ params, request }) => {
      const found = findProjectForUser(Number(params.projectId), getUserId(request))
      if (!found || found.member.role === 'MEMBER') return forbidden()
      return HttpResponse.json(
        invitations.filter(
          (i) =>
            i.project_id === found.project.project_id &&
            (found.member.role === 'PM' ||
              (i.kind === 'MEMBER' && i.project_team_id === found.member.project_team_id)),
        ),
      )
    },
  ),
  http.post<{ projectId: string }, { user_ids: number[] }>(
    `${API}/projects/:projectId/invitations`,
    async ({ params, request }) => {
      const userId = getUserId(request)
      const projectId = Number(params.projectId)
      const pm = projectMembers.find((m) => m.project_id === projectId && m.user_id === userId)
      if (pm && pm.role !== 'PM') return forbidden()
      const { user_ids } = await request.json()
      const project = projects.find((p) => p.project_id === projectId)!
      const created = user_ids.map((inviteeId) => {
        const invitation = {
          invitation_id: Math.max(0, ...invitations.map((i) => i.invitation_id)) + 1,
          kind: 'PL' as const,
          status: 'PENDING' as const,
          project_id: projectId,
          project_name: project.name,
          project_team_id: null,
          team_name: null,
          invited_by: userId ? nameOf(userId) : '',
          invitee_user_id: inviteeId,
          invitee_name: nameOf(inviteeId),
          created_at: new Date().toISOString(),
          excluded_user_ids: [],
        }
        invitations.push(invitation)
        return invitation
      })
      return HttpResponse.json(created, { status: 201 })
    },
  ),
  http.post<{ invitationId: string }>(
    `${API}/invitations/:invitationId/accept`,
    async ({ params, request }) => {
      const userId = getUserId(request)
      const invitation = invitations.find((i) => i.invitation_id === Number(params.invitationId))
      if (!invitation || invitation.invitee_user_id !== userId) return notFound()
      if (invitation.status !== 'PENDING') {
        return HttpResponse.json({ detail: '이미 처리된 초대입니다.' }, { status: 409 })
      }
      const nextMemberId = () => Math.max(...projectMembers.map((m) => m.project_member_id)) + 1

      if (invitation.kind === 'MEMBER') {
        projectMembers.push({
          project_member_id: nextMemberId(),
          project_id: invitation.project_id,
          project_team_id: invitation.project_team_id,
          user_id: userId,
          role: 'MEMBER',
        })
        invitation.status = 'ACCEPTED'
        return HttpResponse.json(
          projectTeams.find((t) => t.project_team_id === invitation.project_team_id),
        )
      }

      const body = (await request.json()) as TeamCreateFromInvitation
      if (!body.name?.trim()) {
        return HttpResponse.json({ detail: '팀 이름을 입력해 주세요.' }, { status: 400 })
      }
      const team = {
        project_team_id: Math.max(...projectTeams.map((t) => t.project_team_id)) + 1,
        project_id: invitation.project_id,
        name: body.name.trim(),
        description: body.description.trim() || null,
        keywords: body.keywords,
        pls: [{ user_id: userId, name: nameOf(userId) }],
        member_count: 1,
      }
      projectTeams.push(team)
      projectMembers.push({
        project_member_id: nextMemberId(),
        project_id: invitation.project_id,
        project_team_id: team.project_team_id,
        user_id: userId,
        role: 'PL',
      })
      invitation.status = 'ACCEPTED'
      // 팀원에게는 멤버 초대가 간다
      for (const memberId of body.member_user_ids) {
        invitations.push({
          ...invitation,
          invitation_id: Math.max(...invitations.map((i) => i.invitation_id)) + 1,
          kind: 'MEMBER',
          status: 'PENDING',
          project_team_id: team.project_team_id,
          team_name: team.name,
          invited_by: nameOf(userId),
          invitee_user_id: memberId,
          invitee_name: nameOf(memberId),
          created_at: new Date().toISOString(),
        })
      }
      return HttpResponse.json(team, { status: 201 })
    },
  ),
  // 멤버 추가: PM 은 모든 팀, PL 은 자기 팀
  http.post<
    { projectId: string },
    { members: { user_id: number; project_team_id: number; role: 'PL' | 'MEMBER' }[] }
  >(`${API}/projects/:projectId/members`, async ({ params, request }) => {
    const projectId = Number(params.projectId)
    const found = findProjectForUser(projectId, getUserId(request))
    if (!found) return notFound()
    if (found.project.status === 'END') {
      return HttpResponse.json({ detail: '종료된 프로젝트입니다.' }, { status: 409 })
    }
    const { member } = found
    const { members } = await request.json()
    if (
      member.role === 'MEMBER' ||
      (member.role === 'PL' && members.some((m) => m.project_team_id !== member.project_team_id))
    ) {
      return forbidden()
    }
    if (members.some((m) => projectMembers.some((x) => x.project_id === projectId && x.user_id === m.user_id))) {
      return HttpResponse.json({ detail: '이미 프로젝트 멤버인 사용자가 포함되어 있습니다.' }, { status: 409 })
    }
    for (const m of members) {
      projectMembers.push({
        project_member_id: Math.max(...projectMembers.map((x) => x.project_member_id)) + 1,
        project_id: projectId,
        project_team_id: m.project_team_id,
        user_id: m.user_id,
        role: m.role,
      })
    }
    const added = new Set(members.map((m) => m.user_id))
    return HttpResponse.json(
      { members: membersOf(projectId).filter((m) => added.has(m.user_id)) },
      { status: 201 },
    )
  }),
  // PL 권한 부여·해제: PM 은 모든 팀, PL 은 자기 팀. 팀의 마지막 PL 은 해제 불가
  http.patch<{ projectId: string; memberId: string }, { role: 'PL' | 'MEMBER' }>(
    `${API}/projects/:projectId/members/:memberId`,
    async ({ params, request }) => {
      const projectId = Number(params.projectId)
      const found = findProjectForUser(projectId, getUserId(request))
      if (!found) return notFound()
      const target = projectMembers.find(
        (m) => m.project_id === projectId && m.project_member_id === Number(params.memberId),
      )
      if (!target) return notFound()
      const { member } = found
      if (
        member.role === 'MEMBER' ||
        target.role === 'PM' ||
        (member.role === 'PL' && target.project_team_id !== member.project_team_id)
      ) {
        return forbidden()
      }
      const { role } = await request.json()
      if (
        target.role === 'PL' &&
        role === 'MEMBER' &&
        projectMembers.filter((m) => m.project_team_id === target.project_team_id && m.role === 'PL')
          .length <= 1
      ) {
        return HttpResponse.json({ detail: '팀에는 PL이 1명 이상 있어야 합니다.' }, { status: 400 })
      }
      target.role = role
      return HttpResponse.json(membersOf(projectId).find((m) => m.project_member_id === target.project_member_id))
    },
  ),
  // 프로젝트 수정: PM 만, 보낸 항목만 변경
  http.patch<{ projectId: string }, { name?: string; status?: 'START' | 'END' }>(
    `${API}/projects/:projectId`,
    async ({ params, request }) => {
      const found = findProjectForUser(Number(params.projectId), getUserId(request))
      if (!found) return notFound()
      if (found.member.role !== 'PM') return forbidden()
      const body = await request.json()
      if (body.name !== undefined) found.project.name = body.name.trim()
      if (body.status !== undefined) found.project.status = body.status
      return HttpResponse.json({
        ...found.project,
        updated_at: new Date().toISOString(),
        my_role: found.member.role,
        my_project_team_id: found.member.project_team_id,
      })
    },
  ),
  // PM 재지정: 새 PM 은 팀에서 빠지고 기존 PM 은 프로젝트에서 제외
  http.put<{ projectId: string }, { user_id: number }>(
    `${API}/projects/:projectId/pm`,
    async ({ params, request }) => {
      const projectId = Number(params.projectId)
      const found = findProjectForUser(projectId, getUserId(request))
      if (!found) return notFound()
      if (found.member.role !== 'PM') return forbidden()
      const { user_id } = await request.json()
      const account = accounts.find((a) => a.user_id === user_id)
      if (!account) return notFound()
      if (account.user_type === 'LIMITED') {
        return HttpResponse.json(
          { detail: 'MANAGER 또는 ADMIN 권한 직원만 PM으로 지정할 수 있습니다.' },
          { status: 403 },
        )
      }
      if (user_id === found.member.user_id) {
        return HttpResponse.json({ detail: '이미 프로젝트 PM입니다.' }, { status: 409 })
      }
      const target = projectMembers.find((m) => m.project_id === projectId && m.user_id === user_id)
      if (
        target?.role === 'PL' &&
        projectMembers.filter(
          (m) => m.project_team_id === target.project_team_id && m.role === 'PL',
        ).length <= 1
      ) {
        return HttpResponse.json(
          { detail: '팀의 마지막 PL은 PM으로 지정할 수 없습니다. 다른 PL을 먼저 지정해주세요.' },
          { status: 400 },
        )
      }
      projectMembers.splice(projectMembers.indexOf(found.member), 1)
      let pm = target
      if (pm) {
        pm.project_team_id = null
        pm.role = 'PM'
      } else {
        pm = {
          project_member_id: Math.max(...projectMembers.map((m) => m.project_member_id)) + 1,
          project_id: projectId,
          project_team_id: null,
          user_id,
          role: 'PM',
        }
        projectMembers.push(pm)
        for (const i of invitations.filter(
          (x) => x.project_id === projectId && x.invitee_user_id === user_id && x.status === 'PENDING',
        )) {
          invitations.splice(invitations.indexOf(i), 1)
        }
      }
      return HttpResponse.json(membersOf(projectId).find((m) => m.user_id === user_id))
    },
  ),
  // 팀 정보 수정: PM 또는 그 팀 PL
  http.patch<
    { projectId: string; teamId: string },
    { name?: string; description?: string | null; keywords?: string[] }
  >(`${API}/projects/:projectId/teams/:teamId`, async ({ params, request }) => {
    const projectId = Number(params.projectId)
    const found = findProjectForUser(projectId, getUserId(request))
    if (!found) return notFound()
    const team = projectTeams.find(
      (t) => t.project_id === projectId && t.project_team_id === Number(params.teamId),
    )
    if (!team) return notFound()
    const { member } = found
    if (!(member.role === 'PM' || (member.role === 'PL' && member.project_team_id === team.project_team_id))) {
      return forbidden()
    }
    const body = await request.json()
    if (
      body.name !== undefined &&
      projectTeams.some(
        (t) => t.project_id === projectId && t.name === body.name && t !== team,
      )
    ) {
      return HttpResponse.json({ detail: '이미 존재하는 팀 이름입니다.' }, { status: 409 })
    }
    if (body.name !== undefined) team.name = body.name.trim()
    if (body.description !== undefined) team.description = body.description?.trim() || null
    if (body.keywords !== undefined) team.keywords = body.keywords
    return HttpResponse.json(team)
  }),
  // 멤버 삭제: PM 은 모든 팀, PL 은 자기 팀. PM 과 팀의 마지막 PL 은 삭제 불가
  http.delete<{ projectId: string; memberId: string }>(
    `${API}/projects/:projectId/members/:memberId`,
    ({ params, request }) => {
      const projectId = Number(params.projectId)
      const found = findProjectForUser(projectId, getUserId(request))
      if (!found) return notFound()
      const { member: requester } = found
      const target = projectMembers.find(
        (m) => m.project_id === projectId && m.project_member_id === Number(params.memberId),
      )
      if (!target) return notFound()
      if (
        requester.role === 'MEMBER' ||
        target.role === 'PM' ||
        (requester.role === 'PL' && target.project_team_id !== requester.project_team_id)
      ) {
        return forbidden()
      }
      if (
        target.role === 'PL' &&
        projectMembers.filter(
          (m) => m.project_team_id === target.project_team_id && m.role === 'PL',
        ).length <= 1
      ) {
        return HttpResponse.json({ detail: '팀에는 PL이 1명 이상 있어야 합니다.' }, { status: 400 })
      }
      projectMembers.splice(projectMembers.indexOf(target), 1)
      return noContent()
    },
  ),
  // 초대 취소: PM 은 모든 초대, PL 은 자기 팀 멤버 초대만
  http.delete<{ projectId: string; invitationId: string }>(
    `${API}/projects/:projectId/invitations/:invitationId`,
    ({ params, request }) => {
      const projectId = Number(params.projectId)
      const found = findProjectForUser(projectId, getUserId(request))
      if (!found) return notFound()
      const invitation = invitations.find(
        (i) => i.project_id === projectId && i.invitation_id === Number(params.invitationId),
      )
      if (!invitation) return notFound()
      const { member } = found
      if (
        !(
          member.role === 'PM' ||
          (member.role === 'PL' &&
            invitation.kind === 'MEMBER' &&
            invitation.project_team_id === member.project_team_id)
        )
      ) {
        return forbidden()
      }
      if (invitation.status !== 'PENDING') {
        return HttpResponse.json({ detail: '이미 수락한 초대입니다.' }, { status: 409 })
      }
      invitations.splice(invitations.indexOf(invitation), 1)
      return noContent()
    },
  ),
  // 초대 거절: 초대받은 본인만
  http.delete<{ invitationId: string }>(
    `${API}/invitations/:invitationId`,
    ({ params, request }) => {
      const invitation = invitations.find((i) => i.invitation_id === Number(params.invitationId))
      if (!invitation || invitation.invitee_user_id !== getUserId(request)) return notFound()
      if (invitation.status !== 'PENDING') {
        return HttpResponse.json({ detail: '이미 수락한 초대입니다.' }, { status: 409 })
      }
      invitations.splice(invitations.indexOf(invitation), 1)
      return noContent()
    },
  ),

  // 제출 흐름 (백엔드 documents 라우터와 같은 경로)
  http.post(`${API}/documents/upload-document`, ({ request }) => uploadDocumentFile(request)),
  http.post(`${API}/documents/document-analysis`, ({ request }) => startDocumentAnalysis(request)),
  http.get<{ versionId: string }>(
    `${API}/documents/document-analysis/result/:versionId`,
    ({ params }) => HttpResponse.json(toAnalysis(Number(params.versionId))),
  ),
  http.get(`${API}/documents/document-analysis/impact/:versionId`, async ({ params }) => {
    const started = uploads.get(Number(params.versionId))
    await delay(600)
    return HttpResponse.json({
      summary: documentReview.summary,
      summaryReady: true,
      impactTeams: started?.grade === 'TEAM_PRIVATE' ? [] : impactCandidates.filter((team) => team.name !== started?.team),
      teamsReady: true,
      teamsError: null,
      placeholder: false,
    })
  }),
  // 실패한 판정 다시 시도: 판정 중 상태를 돌려주고, 다음 조회(위)에서 결과가 온다
  http.post(`${API}/documents/document-analysis/impact/:versionId/retry`, async () => {
    await delay(300)
    return HttpResponse.json({
      summary: documentReview.summary,
      summaryReady: true,
      impactTeams: [],
      teamsReady: false,
      teamsError: null,
      placeholder: true,
    })
  }),
  // 승인권자의 영향 팀 수정 (승인 대기 중)
  http.put<{ approvalId: string }, { teams: string[]; reason: string }>(
    `${API}/documents/approval-request/:approvalId/impact-teams`,
    async ({ request, params }) => {
      const member = getMockMember(request)
      if (member && !canApproveAsMock(member)) return forbidden()
      const { teams, reason } = await request.json()
      const started = uploads.get(Number(params.approvalId))
      if (started) {
        const before = started.targetTeams ?? []
        started.targetTeams = started.grade === 'TEAM_PRIVATE' ? [] : teams.filter((team) => team !== started.team)
        return HttpResponse.json({ approval_id: Number(params.approvalId), version_id: Number(params.approvalId), teams: started.targetTeams, added: started.targetTeams.filter((t) => !before.includes(t)), removed: before.filter((t) => !started.targetTeams?.includes(t)) })
      }
      const before = documentReview.teams.map((t) => t.name)
      documentReview.teams = teams.map(
        (name) =>
          documentReview.teams.find((t) => t.name === name) ?? {
            name,
            reason: '승인권자가 추가',
            confidence: '보통',
            state: 'pending',
            by: '',
            response: null,
            read: 0,
            total: membersOf(1).filter(
              (m) => projectTeams.find((t) => t.project_team_id === m.project_team_id)?.name === name,
            ).length,
          },
      )
      // 사람이 고친 기록은 추론 로그에 남는다
      auditLogs.unshift({
        id: `a-${Date.now()}`,
        at: new Date().toISOString(),
        actor: member?.name ?? '승인권자',
        category: 'AI',
        action: '영향 팀 수정 (승인권자)',
        target: `${documentReview.name} ${documentReview.candidateVersion}`,
        detail: reason || '사유 없음',
        flag: null,
        ai: {
          suggested: before,
          added: teams.filter((t) => !before.includes(t)),
          removed: before.filter((t) => !teams.includes(t)),
          reason,
        },
      })
      return HttpResponse.json({ approval_id: 0, version_id: 0, teams, added: [], removed: [] })
    },
  ),
  http.post<{ versionId: string }>(
    `${API}/documents/approval-request/:versionId`,
    async ({ params, request }) => {
      await delay(300)
      const versionId = Number(params.versionId)
      const started = uploads.get(versionId)
      // 자기 승인·승인 생략은 승인 대기 없이 바로 HEAD 새 버전이 된다
      const direct = started != null && started.mode !== 'approver'
      const doc = documents.find((d) => d.documentId === started?.documentId)
      const body = await request.json() as { teams: string[] }
      if (started) {
        started.targetTeams = started.grade === 'TEAM_PRIVATE' ? [] : body.teams.filter((team) => team !== started.team)
        started.approvalStatus = direct ? 'APPROVED' : 'PENDING'
      }
      return HttpResponse.json({
        analysis_version_id: versionId,
        document_id: started?.documentId ?? 1,
        version_id: versionId,
        approval_id: versionId,
        version_number: direct ? (doc?.version ?? 0) + 1 : null,
        status: direct ? 'APPROVED' : 'PENDING',
        approval_mode: started?.mode === 'self' ? 'SELF' : started?.mode === 'skip' ? 'SKIP' : 'NORMAL',
      })
    },
  ),
  http.post(`${API}/documents/approve-document`, async ({ request }) => {
    const member = getMockMember(request)
    // 승인권자만. 본인 제출 건은 PM·PL 자기 승인만 가능
    if (member && !canApproveAsMock(member)) return forbidden()
    await delay(300)
    const { approval_id } = await request.json() as { approval_id: number }
    const started = uploads.get(approval_id)
    if (started) started.approvalStatus = 'APPROVED'
    else documentReview.status = 'APPROVED'
    return noContent()
  }),
  http.post<never, { approval_id: number; reject_reason: string }>(
    `${API}/documents/reject-document`,
    async ({ request }) => {
      const member = getMockMember(request)
      if (member && !canApproveAsMock(member)) return forbidden()
      const { approval_id, reject_reason: reason } = await request.json()
      if (!reason?.trim()) {
        return HttpResponse.json({ detail: '반려 사유를 입력해 주세요.' }, { status: 400 })
      }
      const started = uploads.get(approval_id)
      if (started) started.approvalStatus = 'REJECTED'
      else documentReview.status = 'REJECTED'
      return noContent()
    },
  ),
  http.patch<{ docId: string }, { policy: ApprovalPolicy }>(
    `${API}/documents/approval-policy/:docId`,
    async ({ params, request }) => {
      const { policy } = await request.json()
      const doc = documents.find((d) => d.id === params.docId)
      if (!doc) return notFound()
      doc.approvalPolicy = policy
      if (documentReview.id === params.docId) documentReview.approvalPolicy = policy
      const row = projectOverview.documents.find((d) => String(d.document_id) === params.docId)
      if (row) row.approval_policy = policy
      return noContent()
    },
  ),
  http.delete<{ docId: string }>(`${API}/documents/:docId`, ({ params, request }) => {
    const index = documents.findIndex((doc) => doc.id === params.docId)
    if (index === -1) return notFound()
    const doc = documents[index]
    const member = getMockMember(request)
    if (!member) return unauthorized()
    if (member.role !== 'PM' && !(member.role === 'PL' && doc.projectTeamId !== null &&
      member.project_team_id === doc.projectTeamId)) return forbidden()
    if (doc.pending) {
      return HttpResponse.json({ detail: '승인 대기 중인 버전을 먼저 처리해주세요.' }, { status: 409 })
    }
    deletedDocumentIds.add(doc.id)
    deletedHeadVersionIds.add(doc.headVersionId)
    documents.splice(index, 1)
    projectOverview.documents = projectOverview.documents.filter((row) => row.document_id !== doc.documentId)
    projectOverview.stats.head_documents = documents.length
    const team = projectOverview.teams.find((row) => row.project_team_id === doc.projectTeamId)
    if (team) team.document_count = Math.max(0, team.document_count - 1)
    const metric = metrics.find((row) => row.key === 'headDocuments')
    if (metric) metric.value = String(documents.length)
    auditLogs.unshift({
      id: `delete-${Date.now()}-${doc.id}`,
      at: new Date().toISOString(),
      actor: member.name,
      category: 'SUBMISSION',
      action: '삭제',
      target: `${doc.name} v${doc.version}`,
      detail: `${member.role} 권한으로 논리 삭제 · 원본 파일 30일 보존 후 영구 삭제 대상`,
      flag: null,
      channel: 'WEB',
      ai: null,
    })
    return noContent()
  }),
  http.delete(`${API}/documents/approval-request/:approvalId`, ({ request }) => {
    const member = getMockMember(request)
    if (member && member.name !== documentReview.submitter) return forbidden()
    documentReview.status = 'CANCELED'
    return noContent()
  }),
  http.get(`${API}/documents/approval-request/:projectId`, () => HttpResponse.json(pendingApprovals)),
  // 버전 상세 = backend DocumentVersionAnalysisResult. 목업 검토 데이터 한 건을 버전 모양으로 돌려준다
  http.get<{ versionId: string }>(`${API}/documents/document-version/:versionId`, ({ params }) => {
    if (deletedHeadVersionIds.has(Number(params.versionId))) return notFound()
    const started = uploads.get(Number(params.versionId))
    const doc = documents.find((d) => d.headVersionId === Number(params.versionId) || d.documentId === started?.documentId)
    const pending = pendingApprovals.find((p) => p.version_id === Number(params.versionId))
    const head = doc?.headVersionId === Number(params.versionId) ? doc : undefined
    return HttpResponse.json({
      version_id: Number(params.versionId),
      project_id: 1,
      document_id: started?.documentId ?? doc?.documentId ?? Number(documentReview.id),
      analysis_version_id: documentReview.analysisId,
      name: started?.fileName ?? pending?.name ?? doc?.name ?? documentReview.name,
      team: started?.team ?? pending?.team ?? doc?.team ?? documentReview.team,
      document_grade: started?.grade ?? SCOPE_TO_GRADE[doc?.scope ?? documentReview.scope],
      head_version_number: head?.version ?? 1,
      base_version_number: head ? Math.max(1, head.version - 1) : 1,
      version_number: head?.version ?? null,
      approval_id: started ? Number(params.versionId) : pending?.approval_id ?? documentReview.approvalId,
      approval_status: started?.approvalStatus ?? (head ? 'APPROVED' : documentReview.status),
      submitter: started ? nameOf(started.userId) : pending?.submitter ?? documentReview.submitter,
      submitter_user_id: started?.userId,
      approver: started ? nameOf(started.approverUserId) : documentReview.approver,
      approver_user_id: started?.approverUserId,
      impact_target_teams: started?.targetTeams ?? documentReview.teams.map((team) => team.name),
      requested_at: pending?.requested_at ?? '2026-11-24T09:10:00+09:00',
      need_approval: documentReview.approvalPolicy === 'SKIP' ? 'N' : 'Y',
      is_self_approval: 'N',
      approval_mode: 'NORMAL',
      reject_reason: null,
      original_filename: documentReview.fileName,
      file_ext: documentReview.ext,
      file_size: 48_213,
      status: 'COMPLETED',
      error: null,
      summary: documentReview.summary,
      parser: { name: 'docx', version: '1.0', paragraph_count: documentReview.parser.paragraphCount },
      changes: [],
      view: documentReview.view,
      overwrite: documentReview.overwrite,
      warnings: [],
      pii: documentReview.pii ?? null,
      placeholder: false,
    })
  }),
  http.patch<{ approvalId: string }, { user_id: number }>(
    `${API}/documents/approval-request/:approvalId`,
    async ({ params, request }) => {
      const member = getMockMember(request)
      if (member && member.name !== documentReview.submitter) return forbidden()
      const { user_id } = await request.json()
      const approver = projectMembers.find((m) => m.user_id === user_id)
      if (!approver) return notFound()
      documentReview.approver = nameOf(approver.user_id)
      return HttpResponse.json({
        approval_id: Number(params.approvalId),
        version_id: Number(params.approvalId),
        user_id: member?.user_id ?? 0,
        to_user_id: approver.project_member_id,
        status: 'PENDING',
        is_self_approval: 'N',
        approval_mode: 'NORMAL',
        version_number: null,
      })
    },
  ),

  // 알림 API 는 백엔드에 있다. partial 모드에서 목업이 실제 응답을 가리지 않도록 여기에 둔다
  http.get(`${API}/notifications`, ({ request }) => {
    const member = getMockMember(request)
    const mine = member
      ? receivedNotifications.filter((n) =>
          n.mockToUserId ? n.mockToUserId === member.user_id : n.mockTeam === member.team,
        )
      : receivedNotifications
    // backend 와 같이 unread_only 면 안 읽은 알림만 (배지 수)
    const unreadOnly = new URL(request.url).searchParams.get('unread_only') === 'true'
    return HttpResponse.json(
      mine.filter((n) => !unreadOnly || n.is_read === 'N').map(withoutMockFields),
    )
  }),
  http.get(`${API}/notifications/sent`, ({ request }) => {
    const member = getMockMember(request)
    // 목업의 보낸 변경은 모두 홍길동이 제출한 건
    return HttpResponse.json(!member || member.name === '홍길동' ? sentChanges : [])
  }),
  // backend: 승인 결과 알림만 읽음 처리 가능. 남의 알림·다른 종류는 404
  http.post<{ id: string }>(`${API}/notifications/:id/read`, ({ params, request }) => {
    const member = getMockMember(request)
    const target = receivedNotifications.find((n) => n.notification_id === Number(params.id))
    if (
      !target ||
      target.type !== 'APPROVAL_RESULT' ||
      (member && target.mockToUserId && target.mockToUserId !== member.user_id)
    ) {
      return notFound()
    }
    target.is_read = 'Y'
    return HttpResponse.json(withoutMockFields(target))
  }),
  // backend: 영향 팀 알림만 응답 가능, 응답하면 is_read 도 Y. 남의 알림·다른 종류는 404
  http.post<{ id: string }, { response: 'NEED_WORK' | 'NOT_NEED' }>(
    `${API}/notifications/response/:id`,
    async ({ params, request }) => {
      const member = getMockMember(request)
      const target = receivedNotifications.find((n) => n.notification_id === Number(params.id))
      if (
        !target ||
        target.type !== 'DOCUMENT_CHANGE' ||
        (member && target.mockTeam !== member.team)
      ) {
        return notFound()
      }
      target.response = (await request.json()).response
      target.is_read = 'Y'
      return HttpResponse.json(withoutMockFields(target))
    },
  ),

  // 문서 이력: 열람·다운로드 기록. 실서버처럼 action·before_id 커서로 거른다
  http.get<{ docId: string }>(`${API}/documents/:docId/history`, async ({ params, request }) => {
    if (deletedDocumentIds.has(params.docId)) return notFound()
    await delay(300)
    const search = new URL(request.url).searchParams
    const action = search.get('action')
    const beforeId = search.get('before_id')
    const limit = Number(search.get('limit') ?? 50)
    const rows = mockAccessLogs(Number(params.docId)).filter(
      (log) =>
        (!action || log.action === action) && (!beforeId || Number(log.id) < Number(beforeId)),
    )
    return HttpResponse.json(rows.slice(0, limit))
  }),

  // 감사 로그 (백엔드 구현됨)
  http.get(`${API}/projects/:projectId/audit-logs`, ({ request }) => {
    // 백엔드처럼 행위·분류·검색·before_id 커서로 거른다
    const params = new URL(request.url).searchParams
    const category = params.get('category')
    const action = params.get('action')
    const actionLabel = AUDIT_ACTIONS.find((item) => item.id === action)?.label
    const q = params.get('q') ?? ''
    const beforeId = params.get('before_id')
    const limit = Number(params.get('limit') ?? 50)
    const start = beforeId ? auditLogs.findIndex((log) => log.id === beforeId) + 1 : 0
    const rows = auditLogs
      .slice(start)
      .filter(
        (log) =>
          (!category || log.category === category) &&
          (!action || log.action === actionLabel) &&
          (!q || log.actor.includes(q) || log.target.includes(q) || log.detail.includes(q)),
      )
    return HttpResponse.json(rows.slice(0, limit))
  }),
  http.get(`${API}/projects/:projectId/overview`, () => HttpResponse.json(projectOverview)),
]

// 백엔드에 아직 없는 API 의 목업
export const pendingHandlers = [

  http.get(`${API}/projects/:projectId/metrics`, () => HttpResponse.json(metrics)),

  // 상세 목업은 요구사항정의서 한 건만 있어 모든 문서에 같은 검토 데이터를 돌려준다
  http.get<{ docId: string }>(`${API}/documents/:docId/review`, ({ params }) =>
    deletedDocumentIds.has(params.docId) ? notFound() : HttpResponse.json(documentReview)),
  http.post<never, { team: string; response: TeamResponse }>(
    `${API}/documents/:docId/responses`,
    async ({ request }) => {
      const member = getMockMember(request)
      const { team, response } = await request.json()
      if (member && member.team !== team) return forbidden()
      documentReview.teams = documentReview.teams.map((t) =>
        t.name === team
          ? {
              ...t,
              state: 'done',
              by: member?.name ?? '',
              response,
              read: Math.min(t.total, t.read + 1),
            }
          : t,
      )
      return noContent()
    },
  ),


  http.post<never, AskAssistantRequest>(`${API}/assistant/ask`, async ({ request }) => {
    const { question } = await request.json()
    await delay(650)
    const matched = assistantKnowledge.find((k) => k.keywords.some((w) => question.includes(w)))
    return HttpResponse.json(matched?.answer ?? assistantFallback)
  }),

  // 실제 백엔드처럼 단계(step) → 검증 전 글자(delta) → 확정 답(final)을 SSE 로 보낸다
  http.post<never, AskAssistantRequest>(
    `${API}/assistant/ask/stream`,
    async ({ request }) => {
      const { question } = await request.json()
      const matched = assistantKnowledge.find((k) => k.keywords.some((w) => question.includes(w)))
      const answer = matched?.answer ?? assistantFallback
      const encoder = new TextEncoder()
      const sse = (event: string, data: object) =>
        encoder.encode(`event: ${event}\ndata: ${JSON.stringify(data)}\n\n`)

      const stream = new ReadableStream({
        async start(controller) {
          for (const label of ['질문 이해 중', '문서 검색 중', '답변 작성 중']) {
            controller.enqueue(sse('step', { step: label, label }))
            await delay(300)
          }
          if (matched) {
            for (let i = 0; i < answer.text.length; i += 6) {
              controller.enqueue(sse('delta', { text: answer.text.slice(i, i + 6) }))
              await delay(40)
            }
            controller.enqueue(sse('step', { step: 'verify', label: '근거 확인 중' }))
            await delay(300)
          }
          controller.enqueue(sse('final', answer))
          controller.close()
        },
      })
      return new HttpResponse(stream, { headers: { 'Content-Type': 'text/event-stream' } })
    },
  ),
]
