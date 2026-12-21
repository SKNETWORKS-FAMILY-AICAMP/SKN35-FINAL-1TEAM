import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query'
import { useEffect, useRef } from 'react'

import { markNotificationRead, notificationQueries } from '../api/notifications'

// 승인 결과 알림(APPROVAL_RESULT) 읽음 처리. 승인 요청은 승인 처리 시 백엔드가,
// 변경 알림은 작업 필요/불필요 응답이 읽음 처리한다
export function useMarkNotificationRead(onError?: (id: string) => void) {
  const queryClient = useQueryClient()
  return useMutation({
    mutationFn: (id: string) => markNotificationRead(id),
    retry: 1,
    onError: (_error, id) => onError?.(id),
    // 종 아이콘·사이드바·대시보드가 같은 ['notifications', ...] 키를 쓴다
    onSuccess: () => queryClient.invalidateQueries({ queryKey: ['notifications'] }),
  })
}

// 버전 화면을 열면 그 버전의 승인 결과 알림을 읽음 처리한다.
// 알림 페이지·종 드롭다운 링크로 오든, 문서 목록에서 직접 오든 같은 경로로 처리된다
export function useReadResultsOnVisit(versionId: number, loaded: boolean) {
  const { data: received = [] } = useQuery(notificationQueries.unread())
  // 목록을 다시 불러오는 사이 같은 알림을 두 번 보내지 않게 한다
  const sent = useRef(new Set<string>())
  const { mutate } = useMarkNotificationRead((id) => sent.current.delete(id))

  useEffect(() => {
    if (!versionId || !loaded) return
    for (const n of received) {
      if (n.kind !== 'APPROVAL_RESULT' || !n.unread || n.versionId !== versionId) continue
      if (sent.current.has(n.id)) continue
      sent.current.add(n.id)
      mutate(n.id)
    }
  }, [versionId, loaded, received, mutate])
}
