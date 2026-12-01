import { queryOptions } from '@tanstack/react-query'

import { request } from './client'

export type Scope = '사내 공개' | '프로젝트 내부' | '팀 내부' | '외부 공유'
export type FileExt = 'DOCX' | 'PPTX' | 'XLSX' | 'MD' | 'PDF' | 'HWP' | 'HWPX' | 'TXT'

// backend/app/pipeline/models.py 의 Location 과 같은 모양
export interface Location {
  page?: number | null
  slide?: number | null
  sheet?: string | null
  row?: number | null
  index?: number | null
}

export type DiffType = 'unchanged' | 'added' | 'removed' | 'modified'

export interface ParagraphDiff {
  id: string
  type: DiffType
  before: string | null
  after: string | null
  author: string | null
  version: string | null
  location: Location
}

export type TeamResponse = '확인 완료' | '영향 없음'

export interface ImpactTeamStatus {
  name: string
  reason: string
  confidence: '높음' | '보통' | '낮음'
  state: 'pending' | 'done'
  by: string
  response: TeamResponse | null
}

export interface ChangeItem {
  paragraphId: string
  type: '추가' | '삭제' | '수정'
  label: string
}

// 화면에서 쓰는 문서 목록 한 줄 (DocumentListItem 을 바꾼 것)
export interface DocumentSummary {
  id: string // 화면 주소용 = String(documentId)
  documentId: number
  headVersionId: number | null // 승인된 버전이 아직 없으면 null → 새 버전 업로드 불가
  projectTeamId: number
  name: string
  team: string
  owner: string
  version: number
  scope: Scope
  updatedAt: string
  changes: number
  pending: boolean
  summary: string
  ext: FileExt
  size: string
}

// GET /documents?project_id= 응답 한 줄. 백엔드 미구현이라 프론트가 정한 모양 (목업과 같음)
export interface DocumentListItem {
  document_id: number
  name: string
  project_team_id: number
  team_name: string
  owner_name: string // HEAD 버전을 올린 사람
  document_grade: DocumentGrade
  head_version_id: number | null
  head_version_number: number | null
  pending: boolean // 검토 중인 제출본이 있는지
  updated_at: string // ISO 시각
  file_ext: string
  file_size: number | null // 바이트
  summary: string | null
  change_count: number | null
}

export type DocumentGrade = 'COMPANY_PUBLIC' | 'PROJECT_PRIVATE' | 'TEAM_PRIVATE' | 'EXTERNAL_SHARED'

const GRADE_LABEL: Record<DocumentGrade, Scope> = {
  COMPANY_PUBLIC: '사내 공개',
  PROJECT_PRIVATE: '프로젝트 내부',
  TEAM_PRIVATE: '팀 내부',
  EXTERNAL_SHARED: '외부 공유',
}

const pad = (n: number) => String(n).padStart(2, '0')

function formatDateTime(iso: string) {
  const d = new Date(iso)
  return `${pad(d.getMonth() + 1)}.${pad(d.getDate())} ${pad(d.getHours())}:${pad(d.getMinutes())}`
}

export function formatFileSize(bytes: number | null) {
  if (bytes == null) return ''
  if (bytes >= 1024 * 1024) return `${(bytes / 1024 / 1024).toFixed(1)} MB`
  return `${Math.max(1, Math.round(bytes / 1024))} KB`
}

function toDocumentSummary(item: DocumentListItem): DocumentSummary {
  return {
    id: String(item.document_id),
    documentId: item.document_id,
    headVersionId: item.head_version_id,
    projectTeamId: item.project_team_id,
    name: item.name,
    team: item.team_name,
    owner: item.owner_name,
    version: item.head_version_number ?? 0,
    scope: GRADE_LABEL[item.document_grade],
    updatedAt: formatDateTime(item.updated_at),
    changes: item.change_count ?? 0,
    pending: item.pending,
    summary: item.summary ?? '',
    ext: item.file_ext.toUpperCase() as FileExt,
    size: formatFileSize(item.file_size),
  }
}

// GET /documents/versions/{version_id}/analysis — 업로드 뒤 파싱·HEAD 비교 결과. 백엔드 미구현
export type AnalysisStatus = 'PENDING' | 'RUNNING' | 'COMPLETED' | 'FAILED'

// backend/app/pipeline/diff/diff.py to_rows(diff, include_meta=False) 한 줄 그대로
export interface ChangeRow {
  유형: string // 추가 · 삭제 · 수정 · 이동, 뒤에 " (표현 수정)"이 붙을 수 있다
  위치: string
  항목: string // 표 칸이 바뀌었을 때 열 이름, 문단이면 빈 값
  '이전 값': string
  '이후 값': string
}

export interface VersionAnalysis {
  version_id: number
  status: AnalysisStatus
  error: string | null // FAILED 일 때 ParseError 안내 문구
  parser: { name: string; version: string } | null
  changes: ChangeRow[] // 새 문서는 []
  overwrite: { count: number; message: string } | null // 새 문서·덮어쓰기 없음이면 null
}

export interface DocumentReview {
  id: string
  name: string
  team: string
  owner: string
  submitter: string
  fileName: string
  headVersion: string
  candidateVersion: string
  baseVersion: string
  submittedAt: string
  scope: Scope
  ext: FileExt
  size: string
  lines: number
  summary: string[]
  verification: { passed: boolean; rewrites: number; checkedAt: string; agent: string }
  overwrite: { count: number; message: string }
  parser: { engine: string; paragraphCount: number }
  paragraphs: ParagraphDiff[]
  changeItems: ChangeItem[]
  teams: ImpactTeamStatus[]
}

const ANALYSIS_POLL_MS = 1000

export const documentQueries = {
  list: (projectId: number) =>
    queryOptions({
      queryKey: ['documents', { projectId }],
      queryFn: async () => {
        const { documents } = await request<{ documents: DocumentListItem[] }>(
          `/documents?project_id=${projectId}`,
        )
        return documents.map(toDocumentSummary)
      },
      enabled: projectId > 0,
    }),
  // 분석은 백그라운드에서 돌기 때문에 끝날 때까지 1초마다 다시 조회한다
  analysis: (versionId: number) =>
    queryOptions({
      queryKey: ['documents', 'versions', versionId, 'analysis'],
      queryFn: () => request<VersionAnalysis>(`/documents/versions/${versionId}/analysis`),
      refetchInterval: (query) => {
        const status = query.state.data?.status
        return status === 'COMPLETED' || status === 'FAILED' ? false : ANALYSIS_POLL_MS
      },
    }),
  review: (docId: string) =>
    queryOptions({
      queryKey: ['documents', docId, 'review'],
      queryFn: () => request<DocumentReview>(`/documents/${docId}/review`),
    }),
}

export function approveDocument(docId: string) {
  return request<void>(`/documents/${docId}/approve`, { method: 'POST' })
}

export function rejectDocument(docId: string, reason: string) {
  return request<void>(`/documents/${docId}/reject`, {
    method: 'POST',
    body: JSON.stringify({ reason }),
  })
}

export function respondToChange(docId: string, team: string, response: TeamResponse) {
  return request<void>(`/documents/${docId}/responses`, {
    method: 'POST',
    body: JSON.stringify({ team, response }),
  })
}

// backend/app/documents/schemas.py 의 DocumentUploadResponse
export interface DocumentUploadResponse {
  document_id: number
  version_id: number
  approval_id: number
  version_number: number | null // 승인할 때 확정된다
  status: 'PENDING' | 'APPROVED' | 'REJECTED'
  original_filename: string
  stored_filename: string
  file_path: string
  file_size: number
  user_id: number
  project_id: number
}

export interface UploadDocumentBody {
  file: File
  projectId: number
  projectTeamId: number
  approverMemberId: number // 승인자의 project_member_id
  // 기존 문서의 새 버전일 때만. 둘 다 있으면 /update, 없으면 /new
  documentId?: number
  baseVersionId?: number
}

export function uploadDocument(body: UploadDocumentBody) {
  const form = new FormData()
  form.append('file', body.file)
  form.append('project_id', String(body.projectId))
  form.append('project_team_id', String(body.projectTeamId))
  form.append('to_user_id', String(body.approverMemberId))
  const isUpdate = body.documentId != null && body.baseVersionId != null
  if (isUpdate) {
    form.append('document_id', String(body.documentId))
    form.append('base_version_id', String(body.baseVersionId))
  }
  return request<DocumentUploadResponse>(
    isUpdate ? '/documents/upload-document/update' : '/documents/upload-document/new',
    { method: 'POST', body: form },
  )
}
