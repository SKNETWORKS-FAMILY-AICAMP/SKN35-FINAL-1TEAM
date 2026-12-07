import { queryOptions } from '@tanstack/react-query'

import { request } from './client'
import type { TeamResponse } from './documents'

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
  | 'CHANGE_REQUEST'

export const NOTIFICATION_KIND_LABEL: Record<NotificationKind, string> = {
  CHANGE: '변경 알림',
  NEW_DOCUMENT: '새 문서',
  APPROVAL_REQUEST: '승인 요청',
  CHANGE_REQUEST: '변경 요청',
}

export interface ReceivedNotification {
  id: string
  kind: NotificationKind
  docId: string
  doc: string
  version: string
  time: string
  from: string
  unread: boolean
  overdue: boolean
  summary: string[]
  targetTeams: string[]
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
      queryFn: () => request<ReceivedNotification[]>('/notifications'),
    }),
  sent: () =>
    queryOptions({
      queryKey: ['notifications', 'sent'],
      queryFn: () => request<SentChange[]>('/notifications/sent'),
    }),
}

export function respondToNotification(id: string, response: TeamResponse) {
  return request<void>(`/notifications/${id}/response`, {
    method: 'POST',
    body: JSON.stringify({ response }),
  })
}
