import { queryOptions } from '@tanstack/react-query'

import { request } from './client'
import { formatDateTime, type TeamResponse } from './documents'

export interface TeamCheck {
  name: string
  state: 'pending' | 'done'
  by: string
  note?: string
}

export interface ConfirmedChange {
  id: string
  docId: string
  doc: string
  from: string
  to: string
  time: string
  unread: boolean
  summary: string[]
  teams: TeamCheck[]
}

// 기획서 5-2 알림 종류. PM·PMO 는 승인권자일 때만 알림을 받는다 (업데이트는 대시보드 최근 업데이트)
export type NotificationKind =
  | 'CHANGE'
  | 'NEW_DOCUMENT'
  | 'APPROVAL_REQUEST'
  | 'APPROVAL_RESULT'
  | 'CHANGE_REQUEST'

export const NOTIFICATION_KIND_LABEL: Record<NotificationKind, string> = {
  CHANGE: '변경 알림',
  NEW_DOCUMENT: '새 문서',
  APPROVAL_REQUEST: '승인 요청',
  APPROVAL_RESULT: '승인 결과',
  CHANGE_REQUEST: '변경 요청',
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
}

// 웹소켓으로 오는 실시간 알림 (backend NotificationEvent)
export interface NotificationEvent {
  type: 'notification'
  data: NotificationResponse
}

// 화면용 알림. 백엔드 응답을 toReceived 로 바꿔 쓴다
export interface ReceivedNotification {
  id: string
  kind: NotificationKind
  href: string // 알림이 가리키는 제출 버전 화면
  docId?: string // 백엔드 알림에는 document_id 가 없다 (변경 요청 대화상자용)
  title: string
  time: string
  unread: boolean
  overdue: boolean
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
    kind: KIND_BY_TYPE[n.type],
    href: `/versions/${n.version_id}`,
    title: n.title,
    time: formatDateTime(n.created_at),
    unread,
    overdue: unread && n.type === 'DOCUMENT_CHANGE' && Date.now() - createdAt > OVERDUE_MS,
    // 영향 팀 알림 본문은 "'문서' 문서가 승인되었습니다.\n요약 줄..." 형태다
    summary: (n.content ?? '').split('\n').filter((line) => line.trim()),
    response: n.response ? RESPONSE_LABEL[n.response] : null,
  }
}

export interface SentChange {
  id: string
  docId: string
  doc: string
  version: string
  time: string
  status: '확인 진행' | '확인 완료'
  summary: string[]
  targetTeams: TeamCheck[]
}

export const notificationQueries = {
  confirmedChanges: () =>
    queryOptions({
      queryKey: ['changes', 'confirmed'],
      queryFn: () => request<ConfirmedChange[]>('/changes?status=confirmed'),
    }),
  received: () =>
    queryOptions({
      queryKey: ['notifications', 'received'],
      // 백엔드 최대 100건. 실시간 알림은 useNotificationSocket 이 이 목록을 다시 불러온다
      queryFn: async () =>
        (await request<NotificationResponse[]>('/notifications?limit=100')).map(toReceived),
    }),
  sent: () =>
    queryOptions({
      queryKey: ['notifications', 'sent'],
      queryFn: () => request<SentChange[]>('/notifications/sent'),
    }),
}

// 영향 팀 알림(DOCUMENT_CHANGE)만 응답할 수 있다. 응답하면 백엔드가 is_read 도 Y 로 바꾼다
export function respondToNotification(id: string, response: TeamResponse) {
  return request<NotificationResponse>(`/notifications/response/${id}`, {
    method: 'POST',
    body: JSON.stringify({ response: RESPONSE_VALUE[response] }),
  })
}
