import type { AssistantAnswer } from '../api/assistant'
import type {
  ChangeRow,
  ChangeView,
  DocumentReview,
  DocumentSummary,
  DocumentSummaryResponse,
  ParagraphDiff,
  Scope,
} from '../api/documents'
import type { AuditLog, ProjectOverview } from '../api/governance'
import type {
  NotificationResponse,
  SentChangeResponse,
  SentTeamStatusResponse,
} from '../api/notifications'
import type { CompanyUser } from '../api/organizations'
import type {
  Invitation,
  PendingApprovalResponse,
  Project,
  ProjectMember,
  ProjectMetric,
  ProjectTeam,
} from '../api/project'
import type { ImpactCandidate } from '../api/submissions'

// 백엔드 구현 API(회사·프로젝트·팀)와 같은 모양의 목업. 테스트 계정 비밀번호는 목업 전용
export const accounts: (CompanyUser & { password: string })[] = [
  {
    user_id: 1,
    dept_id: 1,
    name: '홍길동',
    email: 'gildong.hong@hedy.co.kr',
    user_type: 'LIMITED',
    status: 'ACTIVE',
    password: 'brain2026!',
  },
  {
    user_id: 2,
    dept_id: 3,
    name: '김민준',
    email: 'minjun.kim@hedy.co.kr',
    user_type: 'MANAGER',
    status: 'ACTIVE',
    password: 'brain2026!',
  },
  {
    user_id: 3,
    dept_id: 2,
    name: '박서연',
    email: 'seoyeon.park@hedy.co.kr',
    user_type: 'LIMITED',
    status: 'ACTIVE',
    password: 'brain2026!',
  },
  {
    user_id: 4,
    dept_id: 1,
    name: '최유진',
    email: 'yujin.choi@hedy.co.kr',
    user_type: 'LIMITED',
    status: 'ACTIVE',
    password: 'brain2026!',
  },
  // 프로젝트에 아직 없고 PL 초대만 받은 직원 (초대 수락 → 팀 생성 흐름 확인용)
  {
    user_id: 5,
    dept_id: 2,
    name: '이도윤',
    email: 'doyun.lee@hedy.co.kr',
    user_type: 'LIMITED',
    status: 'ACTIVE',
    password: 'brain2026!',
  },
  {
    user_id: 6,
    dept_id: 2,
    name: '정하늘',
    email: 'haneul.jung@hedy.co.kr',
    user_type: 'LIMITED',
    status: 'ACTIVE',
    password: 'brain2026!',
  },
]

export const projects: Omit<Project, 'my_role'>[] = [
  { project_id: 1, name: '쇼핑몰 구축', status: 'START', created_at: '2026-09-01T09:00:00' },
  { project_id: 2, name: '회원 리뉴얼', status: 'START', created_at: '2026-11-01T09:00:00' },
  { project_id: 3, name: '배송 자동화 PoC', status: 'END', created_at: '2026-06-15T09:00:00' },
]

const SHOP_TEAMS = [
  '기획팀',
  '디자인&퍼블리싱',
  '주문·결제 개발',
  '회원·상품 개발',
  '공통기술·데이터',
  'QA',
  'PMO',
] as const

export const projectTeams: ProjectTeam[] = SHOP_TEAMS.map((name, i) => ({
  project_team_id: i + 1,
  project_id: 1,
  name,
  description: null,
  keywords: [],
  pls: [],
  member_count: 0,
}))

// 팀 이름 → project_team_id (문서 목업이 쓴다)
const TEAM_ID = Object.fromEntries(SHOP_TEAMS.map((name, i) => [name, i + 1])) as Record<
  (typeof SHOP_TEAMS)[number],
  number
>

export const projectMembers: (Omit<ProjectMember, 'name' | 'email'> & { project_id: number })[] = [
  {
    project_member_id: 1,
    project_id: 1,
    project_team_id: 1,
    user_id: 1,
    role: 'MEMBER',
  },
  {
    project_member_id: 2,
    project_id: 1,
    project_team_id: 7,
    user_id: 2,
    role: 'PM',
  },
  {
    project_member_id: 3,
    project_id: 1,
    project_team_id: 3,
    user_id: 3,
    role: 'MEMBER',
  },
  {
    project_member_id: 5,
    project_id: 1,
    project_team_id: 1,
    user_id: 4,
    role: 'PL',
  },
  {
    project_member_id: 4,
    project_id: 2,
    project_team_id: 1,
    user_id: 1,
    role: 'MEMBER',
  },
]

export const metrics: ProjectMetric[] = [
  {
    key: 'headDocuments',
    label: '승인된 HEAD 문서',
    value: '5',
    unit: '건',
    hint: '이번 주 4건 반영',
  },
  { key: 'pendingApprovals', label: '승인 대기', value: '2', unit: '건', hint: '평균 검토 0.8일' },
  { key: 'unreadAlerts', label: '미확인 변경 알림', value: '3', unit: '팀', hint: '2일 경과 1건' },
  { key: 'confirmRate', label: '팀 확인률', value: '25', unit: '%', hint: '4팀 중 1팀 확인' },
]

// 목업 원본 (팀 id 는 projectTeams 와 같다). 아래 documents 에서 백엔드 응답 모양으로 바꾼다
interface MockDocument {
  document_id: number
  name: string
  project_team_id: number
  team_name: string
  owner_name: string
  document_grade: 'COMPANY_PUBLIC' | 'PROJECT_PRIVATE' | 'TEAM_PRIVATE' | 'EXTERNAL_SHARED'
  head_version_id: number | null
  head_version_number: number | null
  pending: boolean
  updated_at: string
  file_ext: string
  file_size: number | null
  summary: string | null
  change_count: number | null
}

const GRADE_LABEL: Record<MockDocument['document_grade'], Scope> = {
  COMPANY_PUBLIC: '사내 공개',
  PROJECT_PRIVATE: '프로젝트 내부',
  TEAM_PRIVATE: '팀 내부',
  EXTERNAL_SHARED: '외부 공유',
}

const mockDocuments: MockDocument[] = [
  {
    document_id: 1,
    name: '요구사항정의서',
    project_team_id: TEAM_ID.기획팀,
    team_name: '기획팀',
    owner_name: '홍길동',
    document_grade: 'PROJECT_PRIVATE',
    head_version_id: 10,
    head_version_number: 2,
    pending: false,
    updated_at: '2026-11-24T09:10:00+09:00',
    file_ext: 'docx',
    file_size: 1_258_291,
    summary: '무료배송 기준 금액과 안내 문구, 적용 시점을 정리했습니다.',
    change_count: 3,
  },
  {
    document_id: 2,
    name: 'UI 가이드',
    project_team_id: TEAM_ID['디자인&퍼블리싱'],
    team_name: '디자인&퍼블리싱',
    owner_name: '홍길동',
    document_grade: 'COMPANY_PUBLIC',
    head_version_id: 20,
    head_version_number: 4,
    pending: false,
    updated_at: '2026-11-23T16:40:00+09:00',
    file_ext: 'pptx',
    file_size: 10_066_330,
    summary: '장바구니 무료배송 배지 위치를 결제 버튼 위로 이동했습니다.',
    change_count: 2,
  },
  {
    document_id: 3,
    name: '배송비 계산 API 명세서',
    project_team_id: TEAM_ID['주문·결제 개발'],
    team_name: '주문·결제 개발',
    owner_name: '홍길동',
    document_grade: 'PROJECT_PRIVATE',
    head_version_id: 30,
    head_version_number: 2,
    pending: false,
    updated_at: '2026-11-22T14:05:00+09:00',
    file_ext: 'md',
    file_size: 94_208,
    summary: '도서산간 추가 배송비가 5,000원으로 조정되었습니다.',
    change_count: 1,
  },
  {
    document_id: 4,
    name: '주문 테이블 정의서',
    project_team_id: TEAM_ID['공통기술·데이터'],
    team_name: '공통기술·데이터',
    owner_name: '홍길동',
    document_grade: 'TEAM_PRIVATE',
    head_version_id: 40,
    head_version_number: 1,
    pending: true,
    updated_at: '2026-11-20T11:12:00+09:00',
    file_ext: 'xlsx',
    file_size: 497_664,
    summary: '주문·배송 테이블 컬럼과 무료배송 여부 플래그를 정의합니다.',
    change_count: 1,
  },
  {
    document_id: 5,
    name: 'QA 테스트 케이스',
    project_team_id: TEAM_ID.QA,
    team_name: 'QA',
    owner_name: '홍길동',
    document_grade: 'EXTERNAL_SHARED',
    head_version_id: 50,
    head_version_number: 5,
    pending: false,
    updated_at: '2026-11-24T08:55:00+09:00',
    file_ext: 'xlsx',
    file_size: 1_153_434,
    summary: '무료배송 경계값 케이스 4건이 추가되었습니다.',
    change_count: 4,
  },
]

// GET /documents?project_id= 목업 = backend DocumentSummary 목록 (승인된 HEAD 가 있는 문서만)
export const documents: DocumentSummaryResponse[] = mockDocuments
  .filter((d) => d.head_version_id != null)
  .map((d) => ({
    id: String(d.document_id),
    documentId: d.document_id,
    headVersionId: d.head_version_id!,
    name: d.name,
    team: d.team_name,
    projectTeamId: d.project_team_id,
    owner: d.owner_name,
    version: d.head_version_number ?? 0,
    scope: GRADE_LABEL[d.document_grade],
    updatedAt: d.updated_at,
    changes: d.change_count ?? 0,
    pending: d.pending,
    summary: d.summary ?? '',
    ext: d.file_ext.toUpperCase() as DocumentSummary['ext'],
    size: `${(d.file_size ?? 0).toLocaleString('en-US')} B`,
    approvalPolicy: d.document_id === 5 ? ('SKIP' as const) : ('REQUIRED' as const),
  }))

const reqDefSummary = [
  '무료배송 기준이 5만 원에서 7만 원으로 올랐습니다.',
  "상품·장바구니의 무료배송 안내 문구가 '7만 원 이상'으로 바뀝니다.",
  '12월 1일 주문부터 적용됩니다.',
]

// GET /documents/approval-request/{project_id} 응답 모양 (backend PendingApprovalRequest)
export const pendingApprovals: PendingApprovalResponse[] = [
  {
    approval_id: 11,
    version_id: 21,
    name: 'UI 가이드',
    version_number: null,
    submitter: '홍길동',
    team: '디자인&퍼블리싱',
    requested_at: '2026-11-24T07:10:00+09:00',
    is_self_approval: 'N',
  },
  {
    approval_id: 12,
    version_id: 22,
    name: '주문 테이블 정의서',
    version_number: null,
    submitter: '홍길동',
    team: '공통기술·데이터',
    requested_at: '2026-11-23T20:15:00+09:00',
    is_self_approval: 'N',
  },
]

// 변경 보기 목업 = backend/app/pipeline/diff/view.py change_view() 결과 모양 (바뀐 문단 + 앞뒤 1문단)
const SECTION = '4. 주문·배송 정책'

function context(id: string, location: string, text: string): ParagraphDiff {
  return {
    id,
    type: 'unchanged',
    before: null,
    after: text,
    location,
    moved_from: null,
    trivial: false,
    segments: [],
    cells: [],
  }
}

const changedBy = { author: '홍길동', version: 'v2' }

export const reviewView: ChangeView = {
  hunks: [
    {
      skipped: 3,
      paragraphs: [
        context(
          'n4',
          `${SECTION} > FR-011 주문 취소 > 문단1`,
          'FR-011 주문 취소 — 결제 완료 후 24시간 이내에는 고객이 직접 취소할 수 있다.',
        ),
        {
          id: 'n5',
          type: 'modified',
          before: 'FR-012 무료배송 기준 금액: 50,000원 이상',
          after: 'FR-012 무료배송 기준 금액: 70,000원 이상',
          location: `${SECTION} > FR-012 무료배송 기준 > 문단1`,
          moved_from: null,
          trivial: false,
          segments: [
            { op: 'equal', old: 'FR-012 무료배송 기준 금액: ', new: 'FR-012 무료배송 기준 금액: ' },
            { op: 'replace', old: '5', new: '7' },
            { op: 'equal', old: '0,000원 이상', new: '0,000원 이상' },
          ],
          cells: [],
          ...changedBy,
        },
        {
          id: 'n6',
          type: 'modified',
          before: '상품 상세·장바구니 안내 문구 — “5만 원 이상 무료배송”',
          after: '상품 상세·장바구니 안내 문구 — “7만 원 이상 무료배송”',
          location: `${SECTION} > FR-012 무료배송 기준 > 문단2`,
          moved_from: null,
          trivial: false,
          segments: [
            { op: 'equal', old: '상품 상세·장바구니 안내 문구 — “', new: '상품 상세·장바구니 안내 문구 — “' },
            { op: 'replace', old: '5', new: '7' },
            { op: 'equal', old: '만 원 이상 무료배송”', new: '만 원 이상 무료배송”' },
          ],
          cells: [],
          ...changedBy,
        },
        {
          id: 'n7',
          type: 'added',
          before: null,
          after:
            '변경된 기준은 12월 1일 주문부터 적용한다. 11월 30일 이전에 생성된 주문에는 기존 5만 원 기준이 유지된다.',
          location: `${SECTION} > FR-012 무료배송 기준 > 문단3`,
          moved_from: null,
          trivial: false,
          segments: [],
          cells: [],
          ...changedBy,
        },
        context(
          'n8',
          `${SECTION} > FR-013 도서산간 배송비 > 문단1`,
          'FR-013 도서산간 배송비 — 제주 및 도서산간 지역은 추가 배송비 5,000원을 부과한다.',
        ),
      ],
    },
    {
      skipped: 6,
      paragraphs: [
        context('n15', `${SECTION} > 표 2 배송비 기준`, '구분: 도서  |  기준 금액: 10,000  |  배송비: 2,500'),
        {
          id: 'n16',
          type: 'modified',
          before: '구분: 일반  |  기준 금액: 50,000  |  배송비: 3,000',
          after: '구분: 일반  |  기준 금액: 70,000  |  배송비: 3,000',
          location: `${SECTION} > 표 2 배송비 기준 > 일반`,
          moved_from: null,
          trivial: false,
          segments: [
            { op: 'equal', old: '구분: 일반  |  기준 금액: ', new: '구분: 일반  |  기준 금액: ' },
            { op: 'replace', old: '5', new: '7' },
            { op: 'equal', old: '0,000  |  배송비: 3,000', new: '0,000  |  배송비: 3,000' },
          ],
          cells: [{ column: '기준 금액', old: '50,000', new: '70,000' }],
          ...changedBy,
        },
      ],
    },
  ],
  skipped_after: 9,
  meta: [
    {
      id: 'n1',
      type: 'modified',
      before: '항목: 작성자  |  내용: 김기획',
      after: '항목: 작성자  |  내용: 홍길동',
      location: '1쪽 > 표 1',
      moved_from: null,
      trivial: false,
      segments: [],
      cells: [{ column: '작성자', old: '김기획', new: '홍길동' }],
      ...changedBy,
    },
    {
      id: 'n2',
      type: 'added',
      before: null,
      after: '버전: v2  |  일자: 2026-11-23  |  변경 내용: 무료배송 기준 금액 상향  |  작성자: 홍길동',
      location: '2쪽 > 개정 이력',
      moved_from: null,
      trivial: false,
      segments: [],
      cells: [],
      ...changedBy,
    },
  ],
}

export const documentReview: DocumentReview = {
  id: '1',
  name: '요구사항정의서',
  team: '기획팀',
  owner: '홍길동',
  submitter: '홍길동',
  status: 'PENDING',
  approver: '최유진',
  approvalId: 1,
  analysisId: 1,
  approvalPolicy: 'REQUIRED',
  fileName: '요구사항정의서_v2.docx',
  headVersion: 'v1',
  candidateVersion: 'v2',
  baseVersion: 'v1',
  submittedAt: '2026.11.24 09:10',
  scope: '프로젝트 내부',
  ext: 'DOCX',
  size: '1.2 MB',
  lines: 128,
  summary: reqDefSummary,
  verification: { passed: true, rewrites: 1, checkedAt: '09:10', agent: '요약·검증 에이전트' },
  overwrite: {
    count: 1,
    message:
      'HEAD 덮어쓰기 1곳 감지: 다른 사람이 먼저 고친 FR-015 반품 배송비 문단이 이 파일에 없습니다. 그대로 반영하면 그 변경이 사라집니다.',
  },
  pii: { total: 2, by_type: { PHONE: 1, ACCOUNT: 1 } },
  parser: { engine: 'Docling', paragraphCount: 8 },
  view: reviewView,
  teams: [
    {
      name: '디자인&퍼블리싱',
      reason: 'UI 가이드의 무료배송 배지 문구',
      confidence: '높음',
      state: 'pending',
      by: '',
      response: null,
      read: 0,
      total: 3,
    },
    {
      name: '주문·결제 개발',
      reason: '배송비 계산 API의 기준 금액',
      confidence: '높음',
      state: 'pending',
      by: '',
      response: null,
      read: 0,
      total: 4,
    },
    {
      name: '공통기술·데이터',
      reason: '주문 테이블의 무료배송 여부 컬럼',
      confidence: '보통',
      state: 'pending',
      by: '',
      response: null,
      read: 0,
      total: 2,
    },
    {
      name: 'QA',
      reason: '경계값(69,999원/70,000원) 테스트 케이스',
      confidence: '높음',
      state: 'done',
      by: '홍길동',
      response: '작업 필요',
      read: 1,
      total: 4,
    },
  ],
}

const hoursAgo = (h: number) => new Date(Date.now() - h * 60 * 60 * 1000).toISOString()

const notification = (
  n: Pick<NotificationResponse, 'notification_id' | 'type' | 'title' | 'content' | 'created_at'> &
    Partial<NotificationResponse>,
): NotificationResponse => ({
  approval_id: 1,
  version_id: 1,
  response: null,
  project_id: 1,
  to_user_id: 1,
  from_user_id: 1,
  is_read: 'N',
  reminded_at: null,
  ...n,
})

// GET /notifications 응답 모양 (backend NotificationResponse).
// mockToUserId 가 있으면 그 사람에게만, 없으면 mockTeam 팀원에게 간다 (목업 전용 필드)
export const receivedNotifications: (NotificationResponse & {
  mockToUserId?: number
  mockTeam?: string
})[] = [
  {
    ...notification({
      notification_id: 101,
      type: 'APPROVAL_REQUEST',
      title: '문서 승인 요청',
      content: "'요구사항정의서' 문서의 승인을 요청했습니다.",
      created_at: hoursAgo(2),
    }),
    mockToUserId: 4,
  },
  {
    ...notification({
      notification_id: 102,
      type: 'DOCUMENT_CHANGE',
      title: '영향 문서 변경 알림',
      content: ["'요구사항정의서' 문서가 승인되었습니다.", ...reqDefSummary].join('\n'),
      created_at: hoursAgo(2),
    }),
    mockTeam: '주문·결제 개발',
  },
  {
    ...notification({
      notification_id: 103,
      version_id: 2,
      type: 'DOCUMENT_CHANGE',
      title: '영향 문서 변경 알림',
      content: [
        "'UI 가이드' 문서가 승인되었습니다.",
        '장바구니 무료배송 배지 위치가 결제 버튼 위로 이동했습니다.',
        "배지 문구가 '7만 원 이상 무료배송'으로 갱신되었습니다.",
      ].join('\n'),
      created_at: hoursAgo(20),
    }),
    mockTeam: '주문·결제 개발',
  },
  {
    ...notification({
      notification_id: 104,
      version_id: 3,
      type: 'DOCUMENT_CHANGE',
      title: '영향 문서 변경 알림',
      content: [
        "'배송비 계산 API 명세서' 문서가 승인되었습니다.",
        '도서산간 추가 배송비가 3,000원에서 5,000원으로 바뀌었습니다.',
      ].join('\n'),
      created_at: hoursAgo(52),
    }),
    mockTeam: '주문·결제 개발',
  },
  {
    ...notification({
      notification_id: 105,
      version_id: 5,
      type: 'DOCUMENT_CHANGE',
      title: '영향 문서 변경 알림',
      content: ["'QA 테스트 케이스' 문서가 승인되었습니다.", '무료배송 경계값 케이스 4건이 추가되었습니다.'].join('\n'),
      response: 'NOT_NEED',
      is_read: 'Y',
      created_at: hoursAgo(72),
    }),
    mockTeam: '주문·결제 개발',
  },
  {
    ...notification({
      notification_id: 106,
      type: 'APPROVAL_RESULT',
      title: '문서 승인 완료',
      content: "'요구사항정의서' 문서가 승인되었습니다.",
      created_at: hoursAgo(1),
    }),
    mockToUserId: 1,
  },
]

// GET /notifications/sent 목업 = backend SentChangeResponse. 모두 홍길동이 제출한 건
const team = (
  team_id: number,
  team_name: string,
  recipient_count: number,
  responders: string[],
  need_work_count = 0,
): SentTeamStatusResponse => ({
  team_id,
  team_name,
  recipient_count,
  responded_count: responders.length,
  need_work_count,
  responders,
})

export const sentChanges: SentChangeResponse[] = [
  {
    project_id: 1,
    approval_id: 901,
    document_id: 1,
    version_id: 901,
    version_number: 2,
    document_name: '요구사항정의서',
    decided_at: hoursAgo(3),
    summary: reqDefSummary.join('\n'),
    teams: [
      team(1, 'QA', 2, ['이도윤'], 1),
      team(2, '디자인&퍼블리싱', 3, []),
      team(3, '주문·결제 개발', 2, []),
      // 활성 팀원이 없어 알림이 아무에게도 가지 않은 팀
      team(4, '공통기술·데이터', 0, []),
    ],
  },
  {
    project_id: 1,
    approval_id: 902,
    document_id: 2,
    version_id: 902,
    version_number: 4,
    document_name: 'UI 가이드',
    decided_at: hoursAgo(20),
    summary: [
      '장바구니 무료배송 배지 위치가 결제 버튼 위로 이동했습니다.',
      "배지 문구가 '7만 원 이상 무료배송'으로 갱신되었습니다.",
      '모바일 장바구니에도 같은 위치를 적용합니다.',
    ].join('\n'),
    teams: [team(2, '디자인&퍼블리싱', 3, ['박서연', '최유진']), team(3, '주문·결제 개발', 2, ['김민준'])],
  },
  {
    project_id: 1,
    approval_id: 903,
    document_id: 3,
    version_id: 903,
    version_number: 2,
    document_name: '배송비 계산 API 명세서',
    decided_at: hoursAgo(72),
    summary: [
      '도서산간 추가 배송비가 3,000원에서 5,000원으로 바뀌었습니다.',
      '무료배송 기준 금액이 70,000원으로 조정되었습니다.',
      '제주·도서산간 판정 기준이 우편번호 단위로 명시되었습니다.',
    ].join('\n'),
    teams: [team(3, '주문·결제 개발', 2, ['김민준']), team(4, '공통기술·데이터', 0, [])],
  },
]

// GET /documents/document-analysis/result/{id} 목업의 changes (to_rows 결과와 같은 모양)
export const analysisChanges: ChangeRow[] = [
  {
    유형: '수정',
    위치: '4. 주문·배송 정책 · 3번째 문단',
    항목: '',
    '이전 값': 'FR-012 무료배송 기준 금액: 50,000원 이상',
    '이후 값': 'FR-012 무료배송 기준 금액: 70,000원 이상',
  },
  {
    유형: '수정 (표현 수정)',
    위치: '4. 주문·배송 정책 · 4번째 문단',
    항목: '',
    '이전 값': '상품 상세·장바구니 안내 문구 — “5만 원 이상 무료배송”',
    '이후 값': '상품 상세·장바구니 안내 문구 — “7만 원 이상 무료배송”',
  },
  {
    유형: '추가',
    위치: '4. 주문·배송 정책 · 5번째 문단',
    항목: '',
    '이전 값': '',
    '이후 값':
      '변경된 기준은 12월 1일 주문부터 적용한다. 11월 30일 이전에 생성된 주문에는 기존 5만 원 기준이 유지된다.',
  },
  {
    유형: '수정',
    위치: '표 2 배송비 기준 · 2행',
    항목: '기준 금액',
    '이전 값': '50,000',
    '이후 값': '70,000',
  },
]

// 파일명에 "개인정보"가 들어간 제출의 추가 변경 행: 개인정보는 pipeline이 가린 토큰으로 내려온다
export const analysisPiiChange: ChangeRow = {
  유형: '수정',
  위치: '1. 개요 · 담당자 표 · 2행',
  항목: '연락처',
  '이전 값': '배송 문의 담당 [PHONE_3f9a01c2] (주민번호 [RRN_7fdc0c26] 확인 후 처리)',
  '이후 값': '배송 문의 담당 [PHONE_b81e44d0] (주민번호 [RRN_7fdc0c26] 확인 후 처리)',
}

export const impactCandidates: ImpactCandidate[] = [
  {
    name: '디자인&퍼블리싱',
    checked: true,
    confidence: '높음',
    reason: 'UI 가이드의 무료배송 배지 문구',
  },
  {
    name: '주문·결제 개발',
    checked: true,
    confidence: '높음',
    reason: '배송비 계산 API의 기준 금액',
  },
  {
    name: '공통기술·데이터',
    checked: true,
    confidence: '보통',
    reason: '주문 테이블의 무료배송 여부 컬럼',
  },
  {
    name: 'QA',
    checked: true,
    confidence: '높음',
    reason: '경계값(69,999원/70,000원) 테스트 케이스',
  },
  { name: '회원·상품 개발', checked: false, confidence: '낮음', reason: '상품·회원 데이터와 무관' },
  { name: 'PMO', checked: false, confidence: '낮음', reason: '일정·범위 변동 없음' },
]

export const assistantKnowledge: { keywords: string[]; answer: AssistantAnswer }[] = [
  {
    keywords: ['무료배송', '배송 기준', '배송비', '무료 배송'],
    answer: {
      text: '7만 원입니다. 12월 1일 주문부터 적용됩니다.',
      sources: [{ doc: '요구사항정의서', version: 'HEAD v2', section: 'FR-012', document_id: 1, version_id: 10 }],
    },
  },
  {
    keywords: ['지난주', '이번주', '뭐 바뀐', '변경 이력'],
    answer: {
      text: '지난주에는 4개 문서가 승인되었습니다. ① 요구사항정의서 v1→v2: 무료배송 기준 5만 원 → 7만 원, ② UI 가이드 v3→v4: 장바구니 무료배송 배지 위치를 결제 버튼 위로 이동, ③ 배송비 계산 API 명세서 v1→v2: 도서산간 추가 배송비 3,000원 → 5,000원, ④ QA 테스트 케이스 v4→v5: 무료배송 경계값 4건 추가.',
      sources: [
        { doc: '요구사항정의서', version: 'HEAD v2', section: '4. 주문·배송 정책', document_id: 1 },
        { doc: '배송비 계산 API 명세서', version: 'HEAD v2', section: '2. 배송비 계산', document_id: 3, version_id: 30 },
      ],
    },
  },
  {
    keywords: ['영향', '우리 팀'],
    answer: {
      text: '이번 요구사항정의서 v2는 QA팀에 직접 영향이 있습니다. 69,999원과 70,000원 경계값 케이스를 다시 확인해야 하고, 12월 1일 이전 주문의 기존 기준 회귀 테스트도 필요합니다. 알림 대상에는 디자인&퍼블리싱, 주문·결제 개발, 공통기술·데이터, QA 4팀이 포함되었습니다.',
      sources: [
        { doc: '요구사항정의서', version: '검토 중 v2', section: 'FR-012 · 적용 시점', document_id: 1 },
        { doc: 'QA 테스트 케이스', version: 'HEAD v5', section: '무료배송 경계값 4건', document_id: 5, version_id: 50 },
      ],
    },
  },
  {
    keywords: ['확인', '할 일', '미확인'],
    answer: {
      text: '확인하지 않은 변경 알림이 3건 있습니다. 그중 배송비 계산 API 명세서 v2는 2일이 지나 리마인드가 발송된 상태입니다. 요구사항정의서 v2는 4팀 중 QA만 확인을 마쳤습니다.',
      sources: [
        {
          doc: '변경 알림',
          version: '미확인 3건',
          section: '리마인드 1건 · 요구사항정의서 v2 1/4',
        },
      ],
    },
  },
  {
    keywords: ['최신본', '화면설계서', '장바구니', '최신'],
    answer: {
      text: '장바구니 화면설계서의 최신 HEAD 문서는 UI 가이드 v4입니다. 승인 2026.11.23 16:40, 공개 범위는 사내 공개이며, 무료배송 배지는 결제 버튼 위에 배치됩니다. 승인 대기 중인 v5 초안은 검색 대상이 아닙니다.',
      sources: [{ doc: 'UI 가이드', version: 'HEAD v4', section: '장바구니 · 무료배송 배지', document_id: 2, version_id: 20 }],
    },
  },
]

export const assistantFallback: AssistantAnswer = {
  text: 'HEAD 문서에서 근거를 찾지 못했습니다. 승인된 문서에 없는 내용은 답하지 않습니다. 질문을 문서명이나 요구사항 ID와 함께 다시 적어주세요.',
  sources: [],
}

// PM(김민준)이 보낸 PL 초대. 이도윤이 수락하면 팀 생성 화면이 열린다
export const invitations: Invitation[] = [
  {
    invitation_id: 1,
    kind: 'PL',
    status: 'PENDING',
    project_id: 1,
    project_name: '쇼핑몰 구축',
    project_team_id: null,
    team_name: null,
    invited_by: '김민준',
    invitee_user_id: 5,
    invitee_name: '이도윤',
    created_at: '2026-12-01T10:00:00+09:00',
    excluded_user_ids: [],
  },
]

export const projectOverview: ProjectOverview = {
  stats: {
    head_documents: 5,
    pending_approvals: 2,
    avg_approval_days: 0.8,
    decided_today: 0,
    member_count: 6,
    unread_alerts: 7,
    overdue_alerts: 1,
  },
  teams: [
    { project_team_id: 1, name: '기획팀', leader_names: ['최유진'], member_count: 2, document_count: 1, unread_alerts: 0, overdue_alerts: 0 },
    { project_team_id: 2, name: '디자인&퍼블리싱', leader_names: [], member_count: 0, document_count: 1, unread_alerts: 3, overdue_alerts: 1 },
    { project_team_id: 3, name: '주문·결제 개발', leader_names: [], member_count: 1, document_count: 1, unread_alerts: 3, overdue_alerts: 1 },
    { project_team_id: 4, name: '회원·상품 개발', leader_names: [], member_count: 0, document_count: 0, unread_alerts: 0, overdue_alerts: 0 },
    { project_team_id: 5, name: '공통기술·데이터', leader_names: [], member_count: 0, document_count: 1, unread_alerts: 1, overdue_alerts: 0 },
    { project_team_id: 6, name: 'QA', leader_names: [], member_count: 0, document_count: 1, unread_alerts: 0, overdue_alerts: 0 },
    { project_team_id: 7, name: 'PMO', leader_names: ['김민준'], member_count: 1, document_count: 0, unread_alerts: 0, overdue_alerts: 0 },
  ],
  documents: [
    { document_id: 1, name: '요구사항정의서', team: '기획팀', head_version: 2, head_version_id: 2, submitter: '홍길동', pending_version_id: 102, requested_at: '2026-12-14T09:00:00+09:00', approval_policy: 'REQUIRED', state: 'PENDING_APPROVAL', approver: '최유진', approved_at: '2026-11-24T09:10:00+09:00', updated_at: '2026-11-24T09:10:00+09:00', read_counts: [{ team: 'QA', responded: 1, total: 4 }, { team: '디자인&퍼블리싱', responded: 0, total: 3 }, { team: '주문·결제 개발', responded: 0, total: 4 }, { team: '공통기술·데이터', responded: 0, total: 2 }] },
    { document_id: 2, name: 'UI 가이드', team: '디자인&퍼블리싱', head_version: 4, head_version_id: 4, submitter: '홍길동', pending_version_id: null, requested_at: null, approval_policy: 'REQUIRED', state: 'HEAD', approver: null, approved_at: '2026-11-23T16:40:00+09:00', updated_at: '2026-11-23T16:40:00+09:00', read_counts: [{ team: '디자인&퍼블리싱', responded: 3, total: 3 }, { team: '주문·결제 개발', responded: 4, total: 4 }] },
    { document_id: 3, name: '배송비 계산 API 명세서', team: '주문·결제 개발', head_version: 2, head_version_id: 2, submitter: '홍길동', pending_version_id: null, requested_at: null, approval_policy: 'REQUIRED', state: 'HEAD', approver: null, approved_at: '2026-11-22T14:05:00+09:00', updated_at: '2026-11-22T14:05:00+09:00', read_counts: [{ team: '주문·결제 개발', responded: 2, total: 4 }, { team: '공통기술·데이터', responded: 2, total: 2 }] },
    { document_id: 4, name: '주문 테이블 정의서', team: '공통기술·데이터', head_version: 1, head_version_id: 1, submitter: '홍길동', pending_version_id: 101, requested_at: '2026-12-14T09:00:00+09:00', approval_policy: 'REQUIRED', state: 'PENDING_APPROVAL', approver: '김민준', approved_at: '2026-11-20T11:12:00+09:00', updated_at: '2026-11-20T11:12:00+09:00', read_counts: [] },
    { document_id: 5, name: 'QA 테스트 케이스', team: 'QA', head_version: 5, head_version_id: 5, submitter: '홍길동', pending_version_id: null, requested_at: null, approval_policy: 'SKIP', state: 'HEAD', approver: null, approved_at: '2026-11-24T08:55:00+09:00', updated_at: '2026-11-24T08:55:00+09:00', read_counts: [{ team: 'QA', responded: 4, total: 4 }, { team: '주문·결제 개발', responded: 1, total: 4 }] },
  ],
}

// 백엔드 GET /projects/{id}/audit-logs 응답 모양 (최신순)
export const auditLogs: AuditLog[] = [
  { id: '12', at: '2026-12-15T16:00:00+09:00', actor: '이준호', category: 'SUBMISSION', action: '승인', target: '기능 목록 v5', detail: '승인 생략 문서 · 덮어쓰기 경고(사라진 문단 2곳)를 확인하고 반영', flag: '승인 없는 덮어쓰기', channel: 'WEB', ai: null },
  { id: '11', at: '2026-12-15T16:00:00+09:00', actor: '이준호', category: 'SUBMISSION', action: '업로드', target: '기능 목록 (v3 기준)', detail: '승인 생략 문서라 바로 반영 · 기능목록_v5.xlsx (21,034 B)', flag: null, channel: 'WEB', ai: null },
  { id: '10', at: '2026-12-15T15:00:00+09:00', actor: '최유진', category: 'SUBMISSION', action: '승인', target: 'UI 가이드 v5', detail: '본인 제출 문서', flag: '자기 승인', channel: 'WEB', ai: null },
  { id: '9', at: '2026-12-15T15:00:00+09:00', actor: '최유진', category: 'SUBMISSION', action: '업로드', target: 'UI 가이드 (v4 기준)', detail: '자기 승인으로 바로 반영 · UI가이드.pdf (1,204,551 B)', flag: null, channel: 'WEB', ai: null },
  { id: '8', at: '2026-12-15T14:00:00+09:00', actor: '최유진', category: 'SUBMISSION', action: '반려', target: '요구사항정의서', detail: '사유: FR-012 적용 시점 누락', flag: null, channel: 'WEB', ai: null },
  { id: '7', at: '2026-12-15T13:00:00+09:00', actor: '홍길동', category: 'SUBMISSION', action: '업로드', target: '요구사항정의서 (v3 기준)', detail: '승인권자 최유진 지정 · 요구사항정의서.docx (50,112 B)', flag: null, channel: 'WEB', ai: null },
  { id: '6', at: '2026-12-15T11:00:00+09:00', actor: '최유진', category: 'SUBMISSION', action: '승인', target: '요구사항정의서 v3', detail: '', flag: null, channel: 'WEB', ai: null },
  { id: '5', at: '2026-12-15T10:00:00+09:00', actor: '홍길동', category: 'SUBMISSION', action: '업로드', target: '요구사항정의서 (v2 기준)', detail: '승인권자 최유진 지정 · 요구사항정의서_수정.docx (49,870 B)', flag: null, channel: 'WEB', ai: null },
  { id: '4', at: '2026-12-15T09:05:00+09:00', actor: '홍길동', category: 'ACCESS', action: '다운로드', target: '요구사항정의서 v2', detail: '요구사항정의서.docx (48,213 B)', flag: null, channel: 'WEB', ai: null },
  { id: '3', at: '2026-12-15T09:02:00+09:00', actor: '박서연', category: 'ACCESS', action: '다운로드', target: '요구사항정의서 v2', detail: '요구사항정의서.docx (48,213 B)', flag: null, channel: 'WEB', ai: null },
  { id: '2', at: '2026-12-15T09:00:00+09:00', actor: '박서연', category: 'ACCESS', action: '열람', target: '요구사항정의서 v2', detail: '', flag: null, channel: 'WEB', ai: null },
  { id: '1', at: '2026-12-14T17:30:00+09:00', actor: '김민준', category: 'ACCESS', action: '열람', target: 'PMO 운영 계획 v3', detail: '', flag: null, channel: 'WEB', ai: null },
]
