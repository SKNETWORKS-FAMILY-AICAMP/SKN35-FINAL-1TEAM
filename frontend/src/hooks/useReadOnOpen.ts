import { useMutation, useQueryClient } from '@tanstack/react-query'

import { markNotificationRead, type ReceivedNotification } from '../api/notifications'

// 승인 결과 알림은 열어 보면 읽음이 된다 (알림 페이지·상단 종 드롭다운 공용).
// 승인 요청은 승인 처리 시 백엔드가, 변경 알림은 응답 버튼이 읽음 처리한다
export function useReadOnOpen() {
  const queryClient = useQueryClient()
  const markRead = useMutation({
    mutationFn: (id: string) => markNotificationRead(id),
    // 종 아이콘·사이드바·대시보드가 같은 ['notifications', ...] 키를 쓴다
    onSuccess: () => queryClient.invalidateQueries({ queryKey: ['notifications'] }),
  })
  const readOnOpen = (n: ReceivedNotification) => {
    if (n.kind === 'APPROVAL_RESULT' && n.unread) markRead.mutate(n.id)
  }
  return { markRead, readOnOpen }
}
