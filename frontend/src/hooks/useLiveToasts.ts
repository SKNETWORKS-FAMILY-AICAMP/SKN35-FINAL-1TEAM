import { useCallback, useEffect, useRef, useState } from 'react'

import {
  toReceived,
  type NotificationResponse,
  type ReceivedNotification,
} from '../api/notifications'

// 실시간 알림 토스트 상태. 웹소켓으로 온 새 알림을 오른쪽 위에 잠깐 띄운다.
// 한 번에 3장까지만 보이고, 넘치면 "새 알림 N건" 한 장으로 묶는다. 5초 뒤 사라지고, 마우스를 올리면 멈춘다

export type LiveToast =
  | { id: string; type: 'notification'; notification: ReceivedNotification; expiresAt: number }
  | { id: string; type: 'summary'; count: number; expiresAt: number }
  | { id: string; type: 'reminder'; count: number; expiresAt: number }

const SHOW_MS = 5000
const MAX_VISIBLE = 3
const TICK_MS = 250

let seq = 0
const nextId = () => `live-${++seq}`

export function useLiveToasts() {
  const [items, setItems] = useState<LiveToast[]>([])
  const paused = useRef(false)

  // 멈춘 동안에는 만료 시각을 그만큼 뒤로 민다
  useEffect(() => {
    if (items.length === 0) return
    const timer = setInterval(() => {
      setItems((list) => {
        if (paused.current) return list.map((t) => ({ ...t, expiresAt: t.expiresAt + TICK_MS }))
        const now = Date.now()
        const kept = list.filter((t) => t.expiresAt > now)
        return kept.length === list.length ? list : kept
      })
    }, TICK_MS)
    return () => clearInterval(timer)
  }, [items.length])

  const push = useCallback((n: NotificationResponse) => {
    setItems((list) => {
      const expiresAt = Date.now() + SHOW_MS
      const notifications = list.filter((t) => t.type === 'notification').length
      const summary = list.find((t) => t.type === 'summary')
      if (summary && summary.type === 'summary') {
        return list.map((t) =>
          t === summary ? { ...summary, count: summary.count + 1, expiresAt } : t,
        )
      }
      if (notifications >= MAX_VISIBLE) {
        // 낱장을 걷고 한 장으로 묶는다 (리마인드 토스트는 그대로 둔다)
        return [
          ...list.filter((t) => t.type === 'reminder'),
          { id: nextId(), type: 'summary', count: notifications + 1, expiresAt },
        ]
      }
      return [
        ...list,
        { id: nextId(), type: 'notification', notification: toReceived(n), expiresAt },
      ]
    })
  }, [])

  const pushReminder = useCallback((count: number) => {
    setItems((list) => [
      ...list.filter((t) => t.type !== 'reminder'),
      { id: nextId(), type: 'reminder', count, expiresAt: Date.now() + SHOW_MS },
    ])
  }, [])

  const dismiss = useCallback((id: string) => {
    setItems((list) => list.filter((t) => t.id !== id))
  }, [])

  const setPaused = useCallback((value: boolean) => {
    paused.current = value
  }, [])

  return { items, push, pushReminder, dismiss, setPaused }
}
