import { infiniteQueryOptions, queryOptions } from '@tanstack/react-query'

import { markKind, parseMarks } from '../components/markedText'
import { expect, expectArray, isRecord, isStringArray, request, requestFile } from './client'
import type { NotificationResponseValue } from './notifications'
import { isSentTeamStatus, sentTeamState, type SentTeamStatusResponse } from './teamStatus'

export type Scope = '사내 공개' | '프로젝트 내부' | '팀 내부' | '외부 공유'
// 공개 범위 뜻 (목록 배지 툴팁·업로드 선택지 설명). 좁은 범위부터 넓은 범위 순서
export const SCOPE_OPTIONS: Scope[] = ['팀 내부', '프로젝트 내부', '사내 공개', '외부 공유']

export const SCOPE_DESC: Record<Scope, string> = {
  '팀 내부': '소유 팀만 열람 · 영향 알림도 팀 내부',
  '프로젝트 내부': '프로젝트 멤버와 소유 팀 (기본값)',
  '사내 공개': '프로젝트 밖 사내 구성원도 열람·검색',
  '외부 공유': '초대된 게스트까지 열람·검색',
}

export type FileExt = 'DOCX' | 'PPTX' | 'XLSX' | 'MD' | 'PDF' | 'HWP' | 'HWPX' | 'TXT'

// 변경 보기 (CHG-06) = backend/app/pipeline/diff/view.py 의 ChangeView.
// 문서 전체가 아니라 바뀐 문단 + 앞뒤 1문단(문맥)만 온다. 문서 전체는 원본 다운로드로 본다
export type DiffType = 'unchanged' | 'added' | 'removed' | 'modified' | 'moved'

// 문단 안 바뀐 구간 (강조용). equal 은 그대로인 부분
export interface DiffSegment {
  op: 'equal' | 'insert' | 'delete' | 'replace'
  old: string
  new: string
}

// 표 행이면 바뀐 칸
export interface CellChange {
  column: string
  old: string
  new: string
  row?: string // 묶음 행 안의 실제 행('3.10')·소계 행 이름. 보통 행은 빈 글자
}

export interface ParagraphDiff {
  id: string // "n12" 새 문서 문단 · "o7" 삭제된 문단 (화면 이동 앵커로도 쓴다)
  type: DiffType // unchanged 는 앞뒤 문맥 문단
  before: string | null // 이전 글 (추가·문맥이면 null)
  after: string | null // 이후 글 (삭제면 null)
  location: string // "4. 주문·배송 정책 > FR-012 무료배송 기준 > 문단3"
  moved_from: string | null // 이동이면 이전 위치
  trivial: boolean // 문장 부호·띄어쓰기만 다름 (표현 수정)
  segments: DiffSegment[]
  cells: CellChange[]
  // 백엔드가 채운다: 그 버전 제출자·버전 (바뀐 문단만)
  author?: string | null
  version?: string | null
}

export interface DiffHunk {
  skipped: number // 이 묶음 앞에서 생략한 바뀌지 않은 문단 수
  paragraphs: ParagraphDiff[]
}

export interface ChangeView {
  hunks: DiffHunk[]
  skipped_after: number
  // 표지·개정 이력 변경 (문서 정보). 문맥 없이 바뀐 것만. 변경 요약·건수에는 넣지 않는다
  meta?: ParagraphDiff[]
}

// 기획서 5-1: 읽음 표시 용도. 어느 쪽을 눌러도 팀별 읽음 카운트가 올라간다
export type TeamResponse = '작업 필요' | '작업 불필요'

// 문서별 승인 설정. 생략 문서는 제출하면 바로 HEAD 에 반영된다 (PM·PL 이 지정)
export type ApprovalPolicy = 'REQUIRED' | 'SKIP'

export const APPROVAL_POLICY_LABEL: Record<ApprovalPolicy, string> = {
  REQUIRED: '승인 필수',
  SKIP: '승인 생략',
}

export interface ImpactTeamStatus {
  name: string
  reason: string
  confidence: '높음' | '보통' | '낮음'
  state: 'pending' | 'done'
  by: string
  response: TeamResponse | null
  read: number // 팀별 읽음 카운트 (예: 1/4)
  total: number
}

export interface ChangeItem {
  paragraphId: string
  type: '추가' | '삭제' | '수정'
  label: string
}

const CHANGE_ITEM_TYPE: Record<Exclude<DiffType, 'unchanged'>, ChangeItem['type']> = {
  added: '추가',
  removed: '삭제',
  modified: '수정',
  moved: '수정',
}

const LABEL_MAX = 48

function clip(text: string) {
  const flat = text.replace(/\s+/g, ' ').trim()
  return flat.length > LABEL_MAX ? `${flat.slice(0, LABEL_MAX)}…` : flat
}

// 사이드바 "변경 요약"의 한 줄: 표 행이면 바뀐 첫 칸, 아니면 문단 앞부분
export function changeItemsOf(view: ChangeView): ChangeItem[] {
  return view.hunks.flatMap((hunk) =>
    hunk.paragraphs.flatMap((p) => {
      if (p.type === 'unchanged') return []
      const cell = p.cells.find((c) => c.old !== c.new)
      // 취소선·빨간 글씨 기호(~~, <red>)는 떼고, 표시만 그은 변경이면 그 이름을 앞에 붙인다
      const plain = (text: string) => parseMarks(text).plain
      const marked = cell ? markKind(cell.old, cell.new) : markKind(p.before ?? '', p.after ?? '')
      const detail = marked
        ? plain(cell ? cell.new : (p.after ?? ''))
        : cell
          ? `${cell.row ? `${cell.row} · ` : ''}${cell.column} ${plain(cell.old) || '(없음)'} → ${plain(cell.new) || '(없음)'}`
          : plain((p.type === 'removed' ? p.before : p.after) ?? '')
      const label =
        p.type === 'moved' ? `(이동) ${detail}` : marked ? `${marked} · ${detail}` : detail
      return [{ paragraphId: p.id, type: CHANGE_ITEM_TYPE[p.type], label: clip(label) }]
    }),
  )
}

// GET /documents?project_id= 한 줄 = backend/app/documents/schemas.py 의 DocumentSummary
// (백엔드가 화면용 이름으로 돌려준다. updatedAt 은 ISO, size 는 "1,234 B" → 화면에서 바꿔 쓴다)
export interface DocumentSummary {
  id: string // 화면 주소용 = String(documentId)
  documentId: number
  headVersionId: number // 목록에는 승인된 HEAD 가 있는 문서만 온다
  name: string
  team: string // 소유 팀 이름. 팀 없는 문서는 "PM 문서"
  projectTeamId: number | null // 소유 팀 id. 팀 없는 PM 문서는 null (새 버전 제출 때 이 값을 보낸다)
  owner: string
  version: number
  scope: Scope
  updatedAt: string // 화면 표시용 "MM.DD HH:mm"
  updatedAtTime: number // 정렬·기간 계산용 (ms). 백엔드 updatedAt 을 그대로 읽은 값
  changes: number
  pending: boolean
  summary: string
  ext: FileExt
  size: string
  approvalPolicy?: ApprovalPolicy // 백엔드 응답에 아직 없음. 없으면 승인 필수로 본다
}

// GET /documents 응답 그대로 (updatedAtTime 은 화면용으로 프론트에서 붙인다)
export type DocumentSummaryResponse = Omit<DocumentSummary, 'updatedAtTime'>

const pad = (n: number) => String(n).padStart(2, '0')

export function formatDateTime(iso: string) {
  const d = new Date(iso)
  if (Number.isNaN(d.getTime())) return iso
  return `${pad(d.getMonth() + 1)}.${pad(d.getDate())} ${pad(d.getHours())}:${pad(d.getMinutes())}`
}

export function formatFileSize(bytes: number | null) {
  if (bytes == null || !Number.isFinite(bytes) || bytes < 0) return ''
  if (bytes === 0) return '0 B'
  if (bytes >= 1024 * 1024) return `${(bytes / 1024 / 1024).toFixed(1)} MB`
  return `${Math.max(1, Math.round(bytes / 1024))} KB`
}

// 백엔드 size "12,345 B" → "12 KB" (숫자가 아니면 그대로)
function readableSize(size: string) {
  const match = /^(\d[\d,]*)\s*B$/i.exec(size.trim())
  return match ? formatFileSize(Number(match[1].replaceAll(',', ''))) : size
}

function isDocumentSummary(value: unknown): value is DocumentSummaryResponse {
  return isRecord(value) && typeof value.id === 'string' && typeof value.documentId === 'number' &&
    typeof value.headVersionId === 'number' && typeof value.name === 'string' && typeof value.team === 'string' &&
    (value.projectTeamId == null || typeof value.projectTeamId === 'number') && typeof value.owner === 'string' &&
    typeof value.version === 'number' && SCOPE_OPTIONS.some((scope) => scope === value.scope) &&
    typeof value.updatedAt === 'string' && typeof value.changes === 'number' && typeof value.pending === 'boolean' &&
    typeof value.summary === 'string' && typeof value.ext === 'string' && typeof value.size === 'string'
}

function toDisplay(doc: DocumentSummaryResponse): DocumentSummary {
  return {
    ...doc,
    ext: doc.ext.toUpperCase() as FileExt,
    updatedAt: formatDateTime(doc.updatedAt),
    updatedAtTime: new Date(doc.updatedAt).getTime() || 0,
    size: readableSize(doc.size),
  }
}

// GET /documents/document-analysis/result/{version_id} — 업로드 뒤 파싱·HEAD 비교 결과
// (version_id 는 분석 시작 응답의 Redis 임시 ID. DB version_id 와 다르다)
export type AnalysisStatus = 'PENDING' | 'RUNNING' | 'COMPLETED' | 'FAILED'

// backend/app/pipeline/diff/diff.py to_rows(diff, include_meta=False) 한 줄 그대로
export interface ChangeRow {
  유형: string // 추가 · 삭제 · 수정 · 이동, 뒤에 " (표현 수정)"이 붙을 수 있다. 표시만 그은 변경은 "삭제 표시(취소선)" · "변경 표시(빨간 글씨)"
  위치: string
  항목: string // 표 칸이 바뀌었을 때 열 이름, 문단이면 빈 값
  '이전 값': string
  '이후 값': string
}

export interface VersionAnalysis {
  version_id: number
  status: AnalysisStatus
  error: string | null // FAILED 일 때 안내 문구 (파일을 못 읽음, AI 지시로 보이는 문장 등). 업로드 화면에 그대로 보여 준다
  parser: { name: string; version: string } | null
  changes: ChangeRow[] // 새 문서는 []
  overwrite: { count: number; message: string } | null // 새 문서·덮어쓰기 없음이면 null
  placeholder: boolean // 백엔드가 아직 실제 분석 없이 빈 결과를 줄 때 true
  // 아래 셋은 백엔드 스키마에 추가 요청 중 (없으면 빈 값으로 본다)
  warnings?: string[] // 파싱 경고 (스캔본 의심 쪽, 병합 셀 등)
  pii?: PiiSummary // 가린 개인정보 (SEC-01·03, APV-07)
  view?: ChangeView | null // 변경 보기 묶음 (새 문서면 null). 승인 때 버전과 함께 저장돼 변경 보기 화면에 쓰인다
  minor?: MinorInfo | null // 경미한 변경 판단 (규칙). is_minor 면 승인·영향 팀 알림 없이 바로 HEAD 에 반영된다
  // AI 지시로 보이는 문장(SUB-03)은 표시하지 않고 분석 실패(FAILED + error)로 온다
}

// backend MinorInfo: 공백·줄바꿈·문장부호·받침 오타만 바뀐 제출 (숫자·ID·기호·모음 변경은 경미 아님)
export interface MinorInfo {
  is_minor: boolean
  reason: string // 화면에 그대로 보여 줄 한 줄
  typos: number // 오타로 본 글자 수
}

// 승인 방식. MINOR = 경미한 변경 자동 반영 (기록에 "자동 반영(경미)")
export type ApprovalModeValue = 'SKIP' | 'SELF' | 'NORMAL' | 'MINOR'

// 개인정보 종류. 화면에는 [PHONE_1a2b3c4d] 같은 토큰으로 나온다 (같은 값은 같은 토큰)
export type PiiType = 'RRN' | 'PHONE' | 'ACCOUNT' | 'ADDRESS'

export interface PiiSummary {
  total: number // 문서 안 서로 다른 값 수
  by_type: Partial<Record<PiiType, number>>
}

// 백엔드 ApprovalStatus 그대로 (CANCELED는 L 하나)
export type SubmissionStatus = 'PENDING' | 'APPROVED' | 'REJECTED' | 'CANCELED'

export interface DocumentReview {
  id: string
  name: string
  team: string
  owner: string
  submitter: string
  submitterUserId?: number | null
  approverUserId?: number | null
  isSelfApproval?: boolean
  status: SubmissionStatus
  approver: string // 현재 승인권자 (자기 승인이면 제출자와 같다)
  approvalId: number // document_approval.approval_id. 승인·반려 요청에 쓴다
  analysisId: number // 제출 때 쓴 분석 임시 ID (analysis_version_id). 제출 취소·승인권자 변경은 approvalId를 쓴다
  approvalPolicy: ApprovalPolicy
  autoMinor?: boolean // 경미한 변경으로 승인 없이 자동 반영된 버전 ("자동 반영(경미)")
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
  pii?: PiiSummary // 승인 화면 "개인정보 N건 감지" (APV-07)
  parser: { engine: string; paragraphCount: number | null } // 문단 수를 모르면 null (화면에서 숨김)
  view: ChangeView // 변경 보기 (CHG-06). 사이드바 변경 목록은 changeItemsOf(view)로 만든다
  teams: ImpactTeamStatus[]
  // 알림 대상으로 확정된 영향 팀 이름. 승인 전에도 있다 (teams 는 승인 뒤 응답 현황). 없으면 teams 이름을 쓴다
  targetTeams?: string[]
  // 실서버: 내가 받은 이 버전의 변경 알림. 응답은 POST /notifications/response/{id} 로 보낸다
  changeNotification?: { id: number; response: TeamResponse | null }
}

// GET /documents/document-version/{version_id} = backend DocumentVersionAnalysisResult
// DB 버전 하나의 문서·파일·승인 정보와 승인 요청 때 저장한 분석 결과 (Redis·원본 파일 없이 읽는다)
export type DocumentGrade =
  'COMPANY_PUBLIC' | 'PROJECT_PRIVATE' | 'TEAM_PRIVATE' | 'EXTERNAL_SHARED'

export const GRADE_TO_SCOPE: Record<DocumentGrade, Scope> = {
  COMPANY_PUBLIC: '사내 공개',
  PROJECT_PRIVATE: '프로젝트 내부',
  TEAM_PRIVATE: '팀 내부',
  EXTERNAL_SHARED: '외부 공유',
}

export const SCOPE_TO_GRADE: Record<Scope, DocumentGrade> = {
  '사내 공개': 'COMPANY_PUBLIC',
  '프로젝트 내부': 'PROJECT_PRIVATE',
  '팀 내부': 'TEAM_PRIVATE',
  '외부 공유': 'EXTERNAL_SHARED',
}

export interface VersionDetail {
  version_id: number
  project_id: number
  document_id: number
  analysis_version_id: number | null
  name: string
  team: string // 팀 없는 문서는 "PM 문서"
  document_grade: DocumentGrade
  head_version_number: number | null
  base_version_number: number | null
  version_number: number | null // 승인 전에는 null
  approval_id: number | null
  approval_status: SubmissionStatus | null
  submitter: string
  submitter_user_id?: number | null
  approver_user_id?: number | null
  approver: string | null // 승인권자를 바꿨으면 바뀐 이름
  requested_at: string | null
  need_approval: 'Y' | 'N'
  is_self_approval: 'Y' | 'N' | null
  approval_mode: ApprovalModeValue | null
  reject_reason: string | null
  original_filename: string | null
  file_ext: string | null // 점 없는 대문자. 예: "PDF"
  file_size: number | null // 바이트
  status: AnalysisStatus
  error: string | null
  summary: string[]
  // paragraph_count: 비교 단위 수 (버전 조회만 채움, 예전 기록은 null)
  parser: { name: string; version: string; paragraph_count?: number | null } | null
  changes: ChangeRow[]
  view: ChangeView | null
  overwrite: { count: number; message: string } | null
  warnings: string[]
  pii: PiiSummary | null
  minor?: MinorInfo | null
  placeholder: boolean
  impact_teams?: SentTeamStatusResponse[] // 승인 후 영향 팀별 응답 현황 (보낸 변경 목록과 같은 집계)
  impact_target_teams?: string[] // 알림 대상 영향 팀 이름 (승인 전에도 채움)
  my_change_notification?: {
    notification_id: number
    response: NotificationResponseValue | null
  } | null
}

const versionLabel = (n: number | null | undefined) => (n != null ? `v${n}` : '')

const EMPTY_VIEW: ChangeView = { hunks: [], skipped_after: 0 }

const TEAM_RESPONSE: Record<NotificationResponseValue, TeamResponse> = {
  NEED_WORK: '작업 필요',
  NOT_NEED: '작업 불필요',
}

// 팀원 1명 이상이 응답하면 확인 완료로 본다 (보낸 변경 목록과 같은 기준)
function teamFromSent(team: SentTeamStatusResponse): ImpactTeamStatus {
  const responded = sentTeamState(team) === 'done'
  return {
    name: team.team_name,
    reason: '',
    confidence: '보통',
    state: responded ? 'done' : 'pending',
    by: team.responders.join(', '),
    response: !responded ? null : team.need_work_count > 0 ? '작업 필요' : '작업 불필요',
    read: team.responded_count,
    total: team.recipient_count,
  }
}

// 승인 화면 모양으로 바꾼다. 팀별 확인은 버전 API의 impact_teams 에서 만든다.
// 버전 API에 없는 값(요약 검증, 줄 수 등)은 extra(목업 검토 데이터)에서 가져오고, 그것도 없으면 빈 값으로 둔다
export function reviewFromVersion(detail: VersionDetail, extra?: DocumentReview): DocumentReview {
  const mine = detail.my_change_notification
  return {
    changeNotification: mine
      ? {
          id: mine.notification_id,
          response: mine.response ? TEAM_RESPONSE[mine.response] : null,
        }
      : undefined,
    verification: { passed: false, rewrites: 0, checkedAt: '', agent: '' },
    lines: 0,
    owner: detail.submitter,
    analysisId: detail.analysis_version_id ?? 0,
    ...extra,
    teams: detail.impact_teams?.map(teamFromSent) ?? extra?.teams ?? [],
    targetTeams: detail.impact_target_teams ?? extra?.targetTeams,
    id: String(detail.document_id),
    name: detail.name,
    team: detail.team,
    submitter: detail.submitter,
    submitterUserId: detail.submitter_user_id,
    approverUserId: detail.approver_user_id,
    isSelfApproval: detail.is_self_approval == null ? extra?.isSelfApproval : detail.is_self_approval === 'Y',
    status: detail.approval_status ?? 'PENDING',
    approver: detail.approver ?? '',
    approvalId: detail.approval_id ?? 0,
    approvalPolicy: detail.need_approval === 'N' ? 'SKIP' : 'REQUIRED',
    autoMinor: detail.approval_mode === 'MINOR',
    fileName: detail.original_filename ?? '',
    headVersion: versionLabel(detail.head_version_number) || '없음',
    candidateVersion: versionLabel(detail.version_number) || '새 버전',
    baseVersion: versionLabel(detail.base_version_number) || '없음',
    submittedAt: detail.requested_at ? formatDateTime(detail.requested_at) : '',
    scope: GRADE_TO_SCOPE[detail.document_grade],
    ext: (detail.file_ext ?? '') as FileExt,
    size: formatFileSize(detail.file_size),
    summary: detail.summary,
    overwrite: detail.overwrite ?? { count: 0, message: '' },
    pii: detail.pii ?? undefined,
    parser: {
      engine: detail.parser
        ? `${detail.parser.name} ${detail.parser.version}`
        : (extra?.parser.engine ?? ''),
      paragraphCount: detail.parser?.paragraph_count ?? extra?.parser.paragraphCount ?? null,
    },
    view: detail.view ?? extra?.view ?? EMPTY_VIEW,
  }
}

function isParagraphDiff(value: unknown): value is ParagraphDiff {
  return isRecord(value) && typeof value.id === 'string' && typeof value.location === 'string' &&
    ['unchanged', 'added', 'removed', 'modified', 'moved'].some((type) => type === value.type) &&
    (value.before == null || typeof value.before === 'string') && (value.after == null || typeof value.after === 'string') &&
    Array.isArray(value.segments) && value.segments.every((segment) => isRecord(segment) &&
      ['equal', 'insert', 'delete', 'replace'].includes(String(segment.op)) && typeof segment.old === 'string' && typeof segment.new === 'string') &&
    Array.isArray(value.cells) && value.cells.every((cell) => isRecord(cell) && typeof cell.column === 'string' &&
      typeof cell.old === 'string' && typeof cell.new === 'string')
}

export function isChangeView(value: unknown): value is ChangeView {
  return isRecord(value) && typeof value.skipped_after === 'number' && Array.isArray(value.hunks) &&
    value.hunks.every((hunk) => isRecord(hunk) && typeof hunk.skipped === 'number' &&
      Array.isArray(hunk.paragraphs) && hunk.paragraphs.every(isParagraphDiff)) &&
    (value.meta == null || (Array.isArray(value.meta) && value.meta.every(isParagraphDiff)))
}

function isAnalysis(value: unknown): value is VersionAnalysis {
  return isRecord(value) && typeof value.version_id === 'number' &&
    ['PENDING', 'RUNNING', 'COMPLETED', 'FAILED'].some((status) => status === value.status) &&
    Array.isArray(value.changes) && value.changes.every((row) => isRecord(row) &&
      ['유형', '위치', '항목', '이전 값', '이후 값'].every((key) => typeof row[key] === 'string')) &&
    (value.view == null || isChangeView(value.view)) &&
    (value.parser == null || (isRecord(value.parser) && typeof value.parser.name === 'string' && typeof value.parser.version === 'string')) &&
    (value.overwrite == null || (isRecord(value.overwrite) && typeof value.overwrite.count === 'number' && typeof value.overwrite.message === 'string')) &&
    (value.warnings == null || isStringArray(value.warnings)) &&
    (value.error == null || typeof value.error === 'string') &&
    (value.pii == null || (isRecord(value.pii) && typeof value.pii.total === 'number' && isRecord(value.pii.by_type))) &&
    (value.minor == null || (isRecord(value.minor) && typeof value.minor.is_minor === 'boolean' && typeof value.minor.reason === 'string')) &&
    typeof value.placeholder === 'boolean'
}

function isVersionDetail(value: unknown): value is VersionDetail {
  return isRecord(value) && isAnalysis(value) && typeof value.project_id === 'number' && typeof value.document_id === 'number' &&
    typeof value.name === 'string' && typeof value.team === 'string' && typeof value.submitter === 'string' &&
    Object.keys(GRADE_TO_SCOPE).some((grade) => grade === value.document_grade) &&
    (value.approval_status == null || ['PENDING', 'APPROVED', 'REJECTED', 'CANCELED'].some((status) => status === value.approval_status)) &&
    isStringArray(value.summary) && (value.impact_target_teams == null || isStringArray(value.impact_target_teams)) &&
    (value.impact_teams == null || (Array.isArray(value.impact_teams) && value.impact_teams.every(isSentTeamStatus))) &&
    (value.my_change_notification == null || (isRecord(value.my_change_notification) && typeof value.my_change_notification.notification_id === 'number' &&
      (value.my_change_notification.response == null || value.my_change_notification.response === 'NEED_WORK' || value.my_change_notification.response === 'NOT_NEED')))
}

const ANALYSIS_POLL_MS = 1000

// /documents/{id}/review 는 목업에만 있다. 실서버 모드에서 부르면 404 만 쌓인다
export const REVIEW_MOCKED = import.meta.env?.DEV === true && import.meta.env.VITE_API_MOCKING === 'all'

// 문서를 여는 주소. 실서버는 HEAD 버전 상세(/versions/:id), 목업은 문서 기준 검토 화면
export function documentPath(doc: Pick<DocumentSummary, 'id' | 'headVersionId'>): string {
  return REVIEW_MOCKED ? `/documents/${doc.id}` : `/versions/${doc.headVersionId}`
}

// 원본 다운로드. GET /documents/download-document?version_id=
// 파일명은 서버가 업로드 때 받은 이름으로 내려준다. 서버가 다운로드 기록(감사 로그)을 남긴다
export function downloadVersionFile(versionId: number) {
  return requestFile(`/documents/download-document?version_id=${versionId}`)
}

// 문서 이력 (사이드 패널). GET /documents/{document_id}/history
// 그 문서의 열람·다운로드 기록 최신순 (감사 로그와 같은 기록). 문서를 볼 수 있는 멤버면 본다
export type DocumentAccessAction = 'VIEW' | 'DOWNLOAD'

export interface DocumentAccessLog {
  id: string
  at: string // ISO
  actor: string
  action: DocumentAccessAction
  version_id: number | null
  version_number: number | null
  file: string | null // 다운로드일 때만 "파일명 (크기 B)"
  channel: 'WEB' | 'MCP'
}

export const HISTORY_PAGE_SIZE = 50

export const historyQueries = {
  // 더 보기는 마지막 id를 before_id로 넘긴다 (한 번에 HISTORY_PAGE_SIZE건)
  ofDocument: (documentId: number, action: DocumentAccessAction | null) =>
    infiniteQueryOptions({
      queryKey: ['documents', documentId, 'history', { action }],
      queryFn: ({ pageParam }) => {
        const params = new URLSearchParams({ limit: String(HISTORY_PAGE_SIZE) })
        if (action) params.set('action', action)
        if (pageParam) params.set('before_id', pageParam)
        return request<DocumentAccessLog[]>(`/documents/${documentId}/history?${params}`)
      },
      initialPageParam: null as string | null,
      getNextPageParam: (last) =>
        last.length < HISTORY_PAGE_SIZE ? null : last[last.length - 1].id,
    }),
}

export const documentQueries = {
  list: (projectId: number) =>
    queryOptions({
      queryKey: ['documents', { projectId }],
      queryFn: async () => {
        const documents = await request<unknown>(
          `/documents?project_id=${projectId}`,
        )
        return expectArray(documents, isDocumentSummary).map(toDisplay)
      },
      enabled: projectId > 0,
    }),
  // 지금 백엔드는 업로드 요청 안에서 분석을 끝내지만, 워커로 옮겨도 그대로 쓰도록 끝날 때까지 1초마다 조회한다
  analysis: (versionId: number) =>
    queryOptions({
      queryKey: ['documents', 'versions', versionId, 'analysis'],
      queryFn: async ({ signal }) => expect(await request<unknown>(`/documents/document-analysis/result/${versionId}`, { signal }), isAnalysis),
      refetchInterval: (query) => {
        const status = query.state.data?.status
        return status === 'COMPLETED' || status === 'FAILED' ? false : ANALYSIS_POLL_MS
      },
    }),
  // 버전 API에 없는 값(팀별 확인·요약 검증 등)의 목업. 실서버(VITE_API_MOCKING=off)에는 없는 API다
  review: (docId: string) =>
    queryOptions({
      queryKey: ['documents', docId, 'review'],
      queryFn: () => request<DocumentReview>(`/documents/${docId}/review`),
    }),
  // 승인 대기 목록 등 version_id만 아는 곳에서 연다 (/versions/:versionId)
  version: (versionId: number) =>
    queryOptions({
      queryKey: ['documents', 'versions', versionId, 'detail'],
      queryFn: async ({ signal }) => expect(await request<unknown>(`/documents/document-version/${versionId}`, { signal }), isVersionDetail),
      enabled: versionId > 0,
    }),
}

export function approveDocument(approvalId: number) {
  return request<void>('/documents/approve-document', {
    method: 'POST',
    body: JSON.stringify({ approval_id: approvalId }),
  })
}

export function rejectDocument(approvalId: number, reason: string) {
  return request<void>('/documents/reject-document', {
    method: 'POST',
    body: JSON.stringify({ approval_id: approvalId, reject_reason: reason }),
  })
}

export function respondToChange(docId: string, team: string, response: TeamResponse) {
  return request<void>(`/documents/${docId}/responses`, {
    method: 'POST',
    body: JSON.stringify({ team, response }),
  })
}

// POST /documents/document-analysis 응답 = backend DocumentAnalysisStartResponse
export interface DocumentAnalysisStartResponse {
  version_id: number // Redis 분석 조회용 임시 ID (DB version_id 와 다름)
  document_id: number | null
  status: AnalysisStatus
  original_filename: string
  stored_filename: string
  file_path: string
  file_size: number
  user_id: number
  project_id: number
  placeholder: boolean
}

export interface StartAnalysisBody {
  uploadId: string // uploadDocumentFile 응답의 upload_id (파일은 미리 올려 둔다)
  projectId: number
  projectTeamId: number | null // 팀 없는 PM 이 올리는 새 문서는 null (보내지 않는다)
  approverMemberId: number // 승인자의 project_member_id
  scope: Scope // 공개 범위. 백엔드 document_grade 로 보낸다 (안 보내면 프로젝트 내부)
  // 기존 문서의 새 버전일 때만 둘 다 보낸다 (없으면 새 문서)
  documentId?: number
  baseVersionId?: number
}

// 미리 올려 둔 파일로 HEAD 비교·영향 팀 판정을 시작한다. DB 에는 승인 요청(approval-request) 때 처음 저장된다.
// 업로드 뒤 준비 작업(파싱·마스킹·인젝션 검사)이 실패했으면 결과가 FAILED + error 로 온다
export function startDocumentAnalysis(body: StartAnalysisBody) {
  const form = new FormData()
  form.append('upload_id', body.uploadId)
  form.append('project_id', String(body.projectId))
  if (body.projectTeamId != null) form.append('project_team_id', String(body.projectTeamId))
  form.append('to_user_id', String(body.approverMemberId))
  form.append('document_grade', SCOPE_TO_GRADE[body.scope])
  if (body.documentId != null && body.baseVersionId != null) {
    form.append('document_id', String(body.documentId))
    form.append('base_version_id', String(body.baseVersionId))
  }
  return request<unknown>('/documents/document-analysis', {
    method: 'POST',
    body: form,
  }).then((value) => expect(value, (item): item is DocumentAnalysisStartResponse => isRecord(item) && typeof item.version_id === 'number' && item.version_id > 0))
}

// POST /documents/upload-document 응답. 가드레일(형식·크기·매크로·악성 파일)을 통과하면 바로 돌아오고,
// 파싱·개인정보 마스킹·인젝션 검사는 뒤에서(Celery) 이어서 한다. 걸리면 400 + detail
// 업로드한 파일과 겹치는 기존 문서 = backend DuplicateDocument. 막지 않고 경고만 한다
export interface DuplicateDocument {
  document_id: number
  name: string
  team: string // 팀 없는 문서는 "PM 문서"
  project_team_id: number | null
  version_number: number | null // 승인된 HEAD 버전. 첫 승인 전의 새 문서면 null
  pending: boolean // 승인 대기 중인 버전이 있음
  // SAME_FILE: 파일 바이트가 같음 · SAME_NAME: 이름이 같음 (확장자 제외, 첫 승인 전 새 문서 포함)
  reasons: ('SAME_FILE' | 'SAME_NAME')[]
}

export interface UploadResponse {
  upload_id: string
  original_filename: string
  file_size: number
  duplicates?: DuplicateDocument[]
}

// 파일을 고르자마자 올린다. 사용자가 문서·승인자를 고르는 동안 서버가 미리 읽어 두어 분석 대기 시간을 줄인다
export function uploadDocumentFile(file: File, projectId: number) {
  const form = new FormData()
  form.append('file', file)
  form.append('project_id', String(projectId))
  return request<unknown>('/documents/upload-document', { method: 'POST', body: form }).then((value) => expect(value, (item): item is UploadResponse =>
    isRecord(item) && typeof item.upload_id === 'string' && !!item.upload_id && typeof item.original_filename === 'string' && typeof item.file_size === 'number' &&
    (item.duplicates == null || (Array.isArray(item.duplicates) && item.duplicates.every((duplicate) => isRecord(duplicate) &&
      typeof duplicate.document_id === 'number' && typeof duplicate.name === 'string' && typeof duplicate.team === 'string' && isStringArray(duplicate.reasons))))))
}

// 문서별 "승인 필수 / 승인 생략" 지정: PM, 그 문서 소유 팀 PL
export function setApprovalPolicy(docId: string, policy: ApprovalPolicy) {
  return request<void>(`/documents/approval-policy/${docId}`, {
    method: 'PATCH',
    body: JSON.stringify({ policy }),
  })
}

// 승인된 HEAD 문서 논리 삭제
export function deleteDocument(documentId: number) {
  return request<void>(`/documents/${documentId}`, { method: 'DELETE' })
}

// 승인 대기 중인 제출 취소. 경로의 ID는 승인 요청 ID (document_approval.approval_id)
export function cancelSubmission(approvalId: number) {
  return request<void>(`/documents/approval-request/${approvalId}`, { method: 'DELETE' })
}

// PATCH /documents/approval-request/{approval_id} 응답 = backend ApprovalApproverUpdateResponse
export interface ApproverChangeResponse {
  approval_id: number
  version_id: number
  user_id: number // 제출자
  to_user_id: number // 새 승인권자의 project_member_id
  status: SubmissionStatus
  is_self_approval: 'Y' | 'N'
  approval_mode: ApprovalModeValue
  version_number: number | null
}

// 제출 뒤에도 승인권자 변경 가능 (승인 대기 중 부재 대응, 기획서 4-1). 제출 내용 수정은 없다: 취소 후 다시 제출
// 새 승인권자는 user_id로 보낸다 (project_member_id가 아니다)
export function changeApprover(approvalId: number, approverUserId: number) {
  return request<ApproverChangeResponse>(`/documents/approval-request/${approvalId}`, {
    method: 'PATCH',
    body: JSON.stringify({ user_id: approverUserId }),
  })
}

// 승인권자가 승인 전에 영향 팀을 추가·제외한다 (teams = 바꾼 뒤 전체 목록). 승인하면 바뀐 팀에 알림이 간다.
// 바꾼 기록은 version_team_impact 에 쌓여 다음 판정의 과거 기록이 된다
export interface ImpactTeamsUpdateResponse {
  approval_id: number
  version_id: number
  teams: string[]
  added: string[]
  removed: string[]
}

export function updateImpactTeams(approvalId: number, teams: string[], reason: string) {
  return request<ImpactTeamsUpdateResponse>(
    `/documents/approval-request/${approvalId}/impact-teams`,
    { method: 'PUT', body: JSON.stringify({ teams, reason }) },
  )
}

// ---- 아래는 백엔드 미구현 (MSW 목업)
