import { useQueryClient } from '@tanstack/react-query'
import { useEffect, useRef } from 'react'

import { BASE_URL, refreshAccessToken, tokenStorage } from '../api/client'
import type { NotificationEvent, NotificationResponse } from '../api/notifications'

// 백엔드 웹소켓이 토큰 검증에 실패하면 1008 로 닫는다
const POLICY_VIOLATION = 1008
const MAX_RETRY_MS = 30_000

// BASE_URL 이 '/api/v1' 처럼 상대 경로면 현재 출처 기준으로 ws(s):// 주소를 만든다
function socketUrl() {
  const url = new URL(`${BASE_URL}/notifications/ws`, window.location.href)
  url.protocol = url.protocol === 'https:' ? 'wss:' : 'ws:'
  return url.toString()
}

// 로그인한 동안 알림 웹소켓을 유지하고, 새 알림이 오면 알림 목록을 다시 불러온다.
// 연결이 없을 때 놓친 알림도 DB 에 저장돼 있어 목록 조회로 보인다 (웹소켓은 즉시 표시용)
// onReminder: 2일 미응답 변경 알림이 리마인드되면 건수와 함께 부른다 (워커 → Redis → 웹소켓)
// onNotification: 새 알림이 오면 알림 내용과 함께 부른다 (오른쪽 위 토스트용)
export function useNotificationSocket(handlers: {
  onReminder?: (count: number) => void
  onNotification?: (notification: NotificationResponse) => void
}) {
  const queryClient = useQueryClient()
  // 콜백이 바뀌어도 웹소켓을 다시 연결하지 않도록 ref 로 최신 값만 들고 있는다
  const handlersRef = useRef(handlers)
  useEffect(() => {
    handlersRef.current = handlers
  }, [handlers])

  useEffect(() => {
    // 목업 모드에는 백엔드 웹소켓이 없다
    if (import.meta.env.DEV && import.meta.env.VITE_API_MOCKING !== 'off') return

    let socket: WebSocket | null = null
    let retryTimer: ReturnType<typeof setTimeout> | undefined
    let retryMs = 1000
    let stopped = false

    const scheduleReconnect = () => {
      if (stopped) return
      retryTimer = setTimeout(connect, retryMs)
      retryMs = Math.min(retryMs * 2, MAX_RETRY_MS)
    }

    function connect() {
      const token = tokenStorage.get()
      if (stopped || !token) return

      socket = new WebSocket(socketUrl())
      // 토큰은 URL 에 넣지 않고 첫 메시지로 보낸다 (접속 로그에 남지 않게)
      socket.onopen = () => socket?.send(JSON.stringify({ type: 'auth', token }))
      socket.onmessage = (message) => {
        let event: { type?: string }
        try {
          event = JSON.parse(message.data as string)
        } catch {
          return
        }
        if (event.type === 'connected') {
          retryMs = 1000
          // 끊겨 있던 동안 쌓인 알림도 다시 불러온다
          queryClient.invalidateQueries({ queryKey: ['notifications'] })
        }
        if (event.type === 'notification_update') {
          // 읽음·응답 현황 변경. 승인 요청이 처리됐을 수 있어 승인 대기 목록도 다시 부른다
          queryClient.invalidateQueries({ queryKey: ['notifications'] })
          queryClient.invalidateQueries({ predicate: (q) => q.queryKey.includes('approvals') })
        }
        if (event.type === 'notification_reminder') {
          // 리마인드된 알림은 목록 맨 위로 올라온다
          queryClient.invalidateQueries({ queryKey: ['notifications'] })
          handlersRef.current.onReminder?.((event as { count?: number }).count ?? 1)
        }
        if (event.type === 'notification') {
          const { data } = event as NotificationEvent
          queryClient.invalidateQueries({ queryKey: ['notifications'] })
          handlersRef.current.onNotification?.(data)
          // 승인 요청·결과는 승인 대기 목록·문서 상태도 바뀐다
          if (data.type !== 'DOCUMENT_CHANGE') {
            queryClient.invalidateQueries({ queryKey: ['documents'] })
            queryClient.invalidateQueries({ predicate: (q) => q.queryKey.includes('approvals') })
          }
        }
      }
      socket.onclose = async (closed) => {
        socket = null
        if (stopped) return
        // access 토큰이 만료돼 인증에 실패했으면 재발급 후 다시 연결한다
        if (closed.code === POLICY_VIOLATION && !(await refreshAccessToken())) return
        scheduleReconnect()
      }
    }

    connect()
    return () => {
      stopped = true
      clearTimeout(retryTimer)
      socket?.close()
    }
  }, [queryClient])
}
