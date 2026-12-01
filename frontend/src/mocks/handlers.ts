import { delay, http, HttpResponse } from 'msw'

import type { LoginRequest } from '../api/auth'
import type { AnalysisStatus, TeamResponse, VersionAnalysis } from '../api/documents'
import {
  accounts,
  analysisChanges,
  assistantFallback,
  assistantKnowledge,
  confirmedChanges,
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

const API = '/api/v1'
// 분석 목업: 업로드 뒤 이 시간이 지나면 다음 상태로 넘어간다
const PENDING_MS = 1000
const RUNNING_MS = 2500

const unauthorized = () => HttpResponse.json({ detail: '로그인이 필요합니다.' }, { status: 401 })
const forbidden = () => HttpResponse.json({ detail: '권한이 없습니다.' }, { status: 403 })
const notFound = () => HttpResponse.json({ detail: '데이터를 찾을 수 없습니다.' }, { status: 404 })
const noContent = () => new HttpResponse(null, { status: 204 })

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
        is_approval: m.is_approval,
      }
    })
}

function findProjectForUser(projectId: number, userId: number | null) {
  const project = projects.find((p) => p.project_id === projectId)
  const member = projectMembers.find((m) => m.project_id === projectId && m.user_id === userId)
  return project && member ? { project, member } : null
}

// backend/app/documents/service.py _upload_document 의 검사 중 화면에서 겪을 만한 것만 흉내 낸다
let nextVersionId = 100

// 업로드한 버전별 분석 진행 상황 (version_id → 정보)
const uploads = new Map<number, { fileName: string; isUpdate: boolean; startedAt: number }>()
async function uploadDocument(request: Request) {
  const userId = getUserId(request)
  if (!userId) return unauthorized()
  const form = await request.formData()
  const file = form.get('file')
  if (!(file instanceof File)) {
    return HttpResponse.json({ detail: '올바르지 않은 파일명입니다.' }, { status: 400 })
  }
  const projectId = Number(form.get('project_id'))
  const approver = membersOf(projectId).find(
    (m) => m.project_member_id === Number(form.get('to_user_id')),
  )
  if (!approver) {
    return HttpResponse.json({ detail: '프로젝트 승인자를 찾을 수 없습니다.' }, { status: 404 })
  }
  if (approver.is_approval !== 'Y') {
    return HttpResponse.json({ detail: '선택한 멤버에게 승인 권한이 없습니다.' }, { status: 403 })
  }
  if (approver.user_id === userId) {
    return HttpResponse.json({ detail: '본인을 승인자로 지정할 수 없습니다.' }, { status: 400 })
  }
  const isUpdate = form.get('document_id') != null && form.get('base_version_id') != null
  const storedFilename = `${crypto.randomUUID().replaceAll('-', '')}${file.name.slice(file.name.lastIndexOf('.')).toLowerCase()}`
  await delay(400)
  const versionId = nextVersionId++
  uploads.set(versionId, { fileName: file.name, isUpdate, startedAt: Date.now() })
  return HttpResponse.json(
    {
      document_id: Number(form.get('document_id')) || 900 + versionId,
      version_id: versionId,
      approval_id: nextVersionId,
      version_number: null,
      status: 'PENDING',
      original_filename: file.name,
      stored_filename: storedFilename,
      file_path: `storage/temp/${storedFilename}`,
      file_size: file.size,
      user_id: userId,
      project_id: projectId,
    },
    { status: 201 },
  )
}

// 파일명으로 결과를 고른다: "암호"가 들어가면 실패, "덮어쓰기"가 들어가면 덮어쓰기 경고
function toAnalysis(versionId: number): VersionAnalysis {
  // 부분 목업 모드에서는 업로드를 실제 백엔드가 받으므로, 처음 조회한 때부터 새 버전으로 친다
  if (!uploads.has(versionId)) {
    uploads.set(versionId, { fileName: '', isUpdate: true, startedAt: Date.now() })
  }
  const { fileName, isUpdate, startedAt } = uploads.get(versionId)!
  const elapsed = Date.now() - startedAt
  const failed = fileName.includes('암호')
  const status: AnalysisStatus =
    elapsed < PENDING_MS
      ? 'PENDING'
      : elapsed < PENDING_MS + RUNNING_MS
        ? 'RUNNING'
        : failed
          ? 'FAILED'
          : 'COMPLETED'
  const completed = status === 'COMPLETED'

  return {
    version_id: versionId,
    status,
    error:
      status === 'FAILED'
        ? '암호가 걸린 문서입니다. 한글에서 암호를 해제한 뒤 다시 올려 주세요.'
        : null,
    parser: completed ? { name: 'kordoc', version: '4.25.31+skn35' } : null,
    changes: completed && isUpdate ? analysisChanges : [],
    overwrite:
      completed && isUpdate && fileName.includes('덮어쓰기')
        ? { count: 2, message: '이 파일을 반영하면 v2의 변경 2곳이 사라집니다' }
        : null,
  }
}

// 백엔드에 이미 구현된 API 의 목업. 백엔드를 띄우지 않고 개발할 때만 쓴다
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

  http.get(`${API}/companies/users`, ({ request }) => {
    if (!getUserId(request)) return unauthorized()
    const users = accounts.map((a) => ({
      user_id: a.user_id,
      dept_id: a.dept_id,
      name: a.name,
      email: a.email,
      user_type: a.user_type,
    }))
    return HttpResponse.json({ users })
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
      my_is_approval: found.member.is_approval,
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
        const leader = members.find(
          (m) => m.project_team_id === t.project_team_id && m.role === 'LEADER',
        )
        return {
          ...t,
          team_leader: leader?.user_id ?? null,
          team_leader_name: leader?.name ?? null,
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

  http.post(`${API}/documents/upload-document/new`, ({ request }) => uploadDocument(request)),
  http.post(`${API}/documents/upload-document/update`, ({ request }) => uploadDocument(request)),
]

// 백엔드에 아직 없는 API 의 목업
export const pendingHandlers = [
  http.get(`${API}/projects/:projectId/metrics`, () => HttpResponse.json(metrics)),
  http.get(`${API}/projects/:projectId/approvals`, () => HttpResponse.json(pendingApprovals)),

  // 목업 문서는 쇼핑몰 구축 프로젝트 하나뿐이라 project_id 와 상관없이 같은 목록을 준다
  http.get(`${API}/documents`, () => HttpResponse.json({ documents })),
  // 상세 목업은 요구사항정의서 한 건만 있어 모든 문서에 같은 검토 데이터를 돌려준다
  http.get(`${API}/documents/:docId/review`, () => HttpResponse.json(documentReview)),
  http.post(`${API}/documents/:docId/approve`, async ({ request }) => {
    const member = getMockMember(request)
    // 승인권자만, 본인 제출 건은 승인 불가
    if (member && (member.is_approval !== 'Y' || member.name === documentReview.submitter)) {
      return forbidden()
    }
    await delay(300)
    return noContent()
  }),
  http.post<never, { reason: string }>(`${API}/documents/:docId/reject`, async ({ request }) => {
    const member = getMockMember(request)
    if (member && (member.is_approval !== 'Y' || member.name === documentReview.submitter)) {
      return forbidden()
    }
    const { reason } = await request.json()
    if (!reason?.trim()) {
      return HttpResponse.json({ detail: '반려 사유를 입력해 주세요.' }, { status: 400 })
    }
    return noContent()
  }),
  http.post<never, { team: string; response: TeamResponse }>(
    `${API}/documents/:docId/responses`,
    async ({ request }) => {
      const member = getMockMember(request)
      const { team, response } = await request.json()
      if (member && member.team !== team) return forbidden()
      documentReview.teams = documentReview.teams.map((t) =>
        t.name === team ? { ...t, state: 'done', by: member?.name ?? '', response } : t,
      )
      return noContent()
    },
  ),

  http.get(`${API}/changes`, () => HttpResponse.json(confirmedChanges)),
  http.get(`${API}/notifications`, ({ request }) => {
    const member = getMockMember(request)
    return HttpResponse.json(
      member
        ? receivedNotifications.filter((n) => n.targetTeams.includes(member.team))
        : receivedNotifications,
    )
  }),
  http.get(`${API}/notifications/sent`, ({ request }) => {
    const member = getMockMember(request)
    // 목업의 보낸 변경은 모두 홍길동이 제출한 건
    return HttpResponse.json(!member || member.name === '홍길동' ? sentChanges : [])
  }),
  http.post<{ id: string }>(`${API}/notifications/:id/response`, ({ params, request }) => {
    const member = getMockMember(request)
    const target = receivedNotifications.find((n) => n.id === params.id)
    if (!target) return notFound()
    if (member && !target.targetTeams.includes(member.team)) return forbidden()
    target.unread = false
    return noContent()
  }),

  http.get<{ versionId: string }>(
    `${API}/documents/versions/:versionId/analysis`,
    ({ params }) => HttpResponse.json(toAnalysis(Number(params.versionId))),
  ),
  http.get(`${API}/documents/versions/:versionId/impact`, async () => {
    await delay(600)
    return HttpResponse.json({ summary: documentReview.summary, impactTeams: impactCandidates })
  }),
  http.post(`${API}/documents/versions/:versionId/approval-request`, async () => {
    await delay(300)
    return noContent()
  }),

  http.post<never, { question: string }>(`${API}/assistant/ask`, async ({ request }) => {
    const { question } = await request.json()
    await delay(650)
    const matched = assistantKnowledge.find((k) => k.keywords.some((w) => question.includes(w)))
    return HttpResponse.json(matched?.answer ?? assistantFallback)
  }),
]
