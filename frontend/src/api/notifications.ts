import { queryOptions } from '@tanstack/react-query'

import { expectArray, isRecord, request } from './client'
import { formatDateTime, type TeamResponse } from './documents'
import { isSentTeamStatus, sentTeamState, type SentTeamStatusResponse } from './teamStatus'
export type { SentTeamStatusResponse } from './teamStatus'

export interface TeamCheck {
  name: string
  state: 'pending' | 'done' | 'none' // none = 알림 받을 팀원이 없음
  by: string
  note?: string
}

// 기획서 5-2 알림 종류. PM·PMO 는 승인권자일 때만 알림을 받는다 (업데이트는 대시보드 최근 업데이트)
export type NotificationKind =
  | 'CHANGE'
  | 'NEW_DOCUMENT'
  | 'APPROVAL_REQUEST'
  | 'APPROVAL_RESULT'

export const NOTIFICATION_KIND_LABEL: Record<NotificationKind, string> = {
  CHANGE: '변경 알림',
  NEW_DOCUMENT: '새 문서',
  APPROVAL_REQUEST: '승인 요청',
  APPROVAL_RESULT: '승인 결과',
}

// GET /notifications 한 줄 = backend NotificationResponse
// to_user_id·from_user_id 는 user_id 가 아니라 project_member_id 다
export type NotificationType = 'APPROVAL_REQUEST' | 'APPROVAL_RESULT' | 'DOCUMENT_CHANGE'
export type NotificationResponseValue = 'NEED_WORK' | 'NOT_NEED'

export interface NotificationResponse {
  notification_id: number
  approval_id: number
  version_id: number
  type: NotificationType
  response: NotificationResponseValue | null
  project_id: number
  to_user_id: number
  from_user_id: number
  title: string
  content: string | null
  is_read: 'Y' | 'N'
  created_at: string
  reminded_at: string | null // 2일 미응답으로 리마인드한 시각 (이 시각 기준으로 목록 맨 위에 온다)
}

export function isNotificationResponse(value: unknown): value is NotificationResponse {
  return isRecord(value) && typeof value.notification_id === 'number' &&
    typeof value.approval_id === 'number' && typeof value.version_id === 'number' &&
    typeof value.project_id === 'number' && typeof value.to_user_id === 'number' && typeof value.from_user_id === 'number' &&
    (value.type === 'APPROVAL_REQUEST' || value.type === 'APPROVAL_RESULT' || value.type === 'DOCUMENT_CHANGE') &&
    (value.response == null || value.response === 'NEED_WORK' || value.response === 'NOT_NEED') &&
    typeof value.title === 'string' && (value.content == null || typeof value.content === 'string') &&
    (value.is_read === 'Y' || value.is_read === 'N') && typeof value.created_at === 'string' &&
    (value.reminded_at == null || typeof value.reminded_at === 'string')
}

// 웹소켓으로 오는 실시간 알림 (backend NotificationEvent)
export interface NotificationEvent {
  type: 'notification'
  data: NotificationResponse
}

// 새 알림 없이 읽음·응답 현황만 바뀌었을 때 오는 신호 (backend NotificationUpdateEvent)
// 승인 처리로 승인 요청 알림이 닫히거나, 영향 팀이 응답해 제출자의 보낸 변경 현황이 바뀐 경우
export interface NotificationUpdateEvent {
  type: 'notification_update'
}

// 화면용 알림. 백엔드 응답을 toReceived 로 바꿔 쓴다
export interface ReceivedNotification {
  id: string
  projectId: number // 알림은 참여 중인 모든 프로젝트 것이 함께 온다
  kind: NotificationKind
  href: string // 알림이 가리키는 제출 버전 화면
  versionId: number
  title: string
  time: string
  unread: boolean
  overdue: boolean
  reminded: boolean
  summary: string[]
  response: TeamResponse | null
}

const KIND_BY_TYPE: Record<NotificationType, NotificationKind> = {
  APPROVAL_REQUEST: 'APPROVAL_REQUEST',
  APPROVAL_RESULT: 'APPROVAL_RESULT',
  DOCUMENT_CHANGE: 'CHANGE',
}

const RESPONSE_VALUE: Record<TeamResponse, NotificationResponseValue> = {
  '작업 필요': 'NEED_WORK',
  '작업 불필요': 'NOT_NEED',
}

const RESPONSE_LABEL: Record<NotificationResponseValue, TeamResponse> = {
  NEED_WORK: '작업 필요',
  NOT_NEED: '작업 불필요',
}

// 기획서 5-2: 응답 없이 2일이 지나면 리마인드 대상
const OVERDUE_MS = 2 * 24 * 60 * 60 * 1000

export function toReceived(n: NotificationResponse): ReceivedNotification {
  const unread = n.is_read === 'N'
  const createdAt = new Date(n.created_at).getTime()
  return {
    id: String(n.notification_id),
    projectId: n.project_id,
    kind: KIND_BY_TYPE[n.type],
    href: `/versions/${n.version_id}`,
    versionId: n.version_id,
    title: n.title,
    time: formatDateTime(n.created_at),
    unread,
    overdue: unread && n.type === 'DOCUMENT_CHANGE' && Date.now() - createdAt > OVERDUE_MS,
    reminded: unread && n.reminded_at != null,
    // 영향 팀 알림 본문은 "'문서' 문서가 승인되었습니다.\n요약 줄..." 형태다
    summary: (n.content ?? '').split('\n').filter((line) => line.trim()),
    response: n.response ? RESPONSE_LABEL[n.response] : null,
  }
}

// GET /notifications/sent 한 줄 = backend SentChangeResponse
export interface SentChangeResponse {
  project_id: number
  approval_id: number
  document_id: number
  version_id: number
  version_number: number | null
  document_name: string
  decided_at: string | null
  summary: string
  teams: SentTeamStatusResponse[]
}

function isSentChange(value: unknown): value is SentChangeResponse {
  return isRecord(value) && typeof value.project_id === 'number' && typeof value.approval_id === 'number' && typeof value.document_id === 'number' &&
    typeof value.version_id === 'number' && typeof value.document_name === 'string' && typeof value.summary === 'string' &&
    (value.decided_at == null || typeof value.decided_at === 'string') && Array.isArray(value.teams) && value.teams.every(isSentTeamStatus)
}

// 팀원 1명 이상이 응답하면 그 팀은 확인 완료로 본다. 인원은 note 로 같이 보여 준다
function toTeamCheck(team: SentTeamStatusResponse): TeamCheck {
  const state = sentTeamState(team)
  if (state === 'none') {
    return { name: team.team_name, state: 'none', by: '', note: '수신자 없음' }
  }
  const needWork = team.need_work_count > 0 ? ` · 작업 필요 ${team.need_work_count}명` : ''
  return {
    name: team.team_name,
    state,
    by: team.responders.join(', '),
    note: `${team.responded_count}/${team.recipient_count}명 응답${needWork}`,
  }
}

export function toSent(change: SentChangeResponse): SentChange {
  const targetTeams = change.teams.map(toTeamCheck)
  // 수신자 없는 팀은 응답할 사람이 없으니 완료 판단에서 뺀다.
  // 모두 수신자 없음이면 every() 가 빈 배열에서 true 가 되므로 따로 표시한다
  const answerable = targetTeams.filter((t) => t.state !== 'none')
  const status: SentChange['status'] =
    answerable.length === 0
      ? '수신자 없음'
      : answerable.every((t) => t.state === 'done')
        ? '확인 완료'
        : '확인 진행'
  return {
    id: String(change.approval_id),
    projectId: change.project_id,
    docId: String(change.document_id),
    versionId: change.version_id,
    doc: change.document_name,
    version: change.version_number ? `v${change.version_number}` : '-',
    time: change.decided_at ? formatDateTime(change.decided_at) : '',
    status,
    summary: change.summary.split('\n').filter((line) => line.trim()),
    targetTeams,
  }
}

export interface SentChange {
  id: string
  projectId: number
  docId: string
  versionId: number // 링크는 실서버에서 열리는 /versions/:versionId 로 간다
  doc: string
  version: string
  time: string
  status: '확인 진행' | '확인 완료' | '수신자 없음'
  summary: string[]
  targetTeams: TeamCheck[]
}

// 안 읽은 알림은 최대 이만큼 불러온다. 이 수에 닿으면 배지를 '99+' 로 보인다
const UNREAD_LIMIT = 100

export function formatUnreadCount(count: number) {
  return count >= UNREAD_LIMIT ? '99+' : String(count)
}

export const notificationQueries = {
  // 배지·미확인 수 전용. 전체 목록(received)은 최근 100건이라 오래된 미확인이 빠질 수 있다
  unread: () =>
    queryOptions({
      queryKey: ['notifications', 'unread'],
      queryFn: async () =>
        expectArray(await request<unknown>(`/notifications?unread_only=true&limit=${UNREAD_LIMIT}`), isNotificationResponse).map(toReceived),
    }),
  received: () =>
    queryOptions({
      queryKey: ['notifications', 'received'],
      // 백엔드 최대 100건. 실시간 알림은 useNotificationSocket 이 이 목록을 다시 불러온다
      queryFn: async () =>
        expectArray(await request<unknown>('/notifications?limit=100'), isNotificationResponse).map(toReceived),
    }),
  sent: () =>
    queryOptions({
      queryKey: ['notifications', 'sent'],
      queryFn: async () =>
        expectArray(await request<unknown>('/notifications/sent?limit=100'), isSentChange).map(toSent),
    }),
}

// 영향 팀 알림(DOCUMENT_CHANGE)만 응답할 수 있다. 응답하면 백엔드가 is_read 도 Y 로 바꾼다
export function respondToNotification(id: string, response: TeamResponse) {
  return request<NotificationResponse>(`/notifications/response/${id}`, {
    method: 'POST',
    body: JSON.stringify({ response: RESPONSE_VALUE[response] }),
  })
}

// 승인 결과 알림(APPROVAL_RESULT)만 열람으로 읽음 처리한다. 승인 요청 알림은 승인 처리 시 백엔드가 닫는다
export function markNotificationRead(id: string) {
  return request<NotificationResponse>(`/notifications/${id}/read`, { method: 'POST' })
}
