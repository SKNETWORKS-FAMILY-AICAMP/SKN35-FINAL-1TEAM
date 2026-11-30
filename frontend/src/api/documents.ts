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

export interface DocumentSummary {
  id: string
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
  // 새 버전 업로드에 필요한 DB id. 백엔드 GET /documents 미구현이라 목업 값 (없으면 새 버전 업로드 불가)
  documentId?: number
  headVersionId?: number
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

export const documentQueries = {
  list: () =>
    queryOptions({
      queryKey: ['documents'],
      queryFn: () => request<DocumentSummary[]>('/documents'),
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
