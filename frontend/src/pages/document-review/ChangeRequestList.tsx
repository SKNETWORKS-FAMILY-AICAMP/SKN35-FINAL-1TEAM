import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query'

import {
  changeRequestQueries,
  closeChangeRequest,
  type ChangeRequestStatus,
} from '../../api/documents'
import Badge, { type BadgeTone } from '../../components/Badge'

const STATUS_TONE: Record<ChangeRequestStatus, BadgeTone> = {
  요청됨: 'warning',
  반영됨: 'accent',
  닫힘: 'neutral',
}

interface ChangeRequestListProps {
  docId: string
  // 문서 제출자·그 팀 PL 은 요청을 닫을 수 있다 (반영됨은 다시 제출하면 자동으로 바뀐다)
  canClose: boolean
}

function ChangeRequestList({ docId, canClose }: ChangeRequestListProps) {
  const queryClient = useQueryClient()
  const { data: requests = [] } = useQuery(changeRequestQueries.ofDocument(docId))

  const close = useMutation({
    mutationFn: (requestId: string) => closeChangeRequest(docId, requestId),
    onSuccess: () =>
      queryClient.invalidateQueries({
        queryKey: changeRequestQueries.ofDocument(docId).queryKey,
      }),
  })

  if (requests.length === 0) return null

  return (
    <section className="panel p-5 md:p-6">
      <div className="flex items-center justify-between gap-2">
        <h2 className="text-subtitle font-semibold text-foreground-50">변경 요청</h2>
        <span className="text-caption text-foreground-500">
          열린 요청 {requests.filter((r) => r.status === '요청됨').length}건
        </span>
      </div>
      <ul className="mt-3 space-y-2">
        {requests.map((r) => (
          <li
            key={r.id}
            className="rounded-md border border-background-700/70 bg-background-900/40 p-3.5"
          >
            <div className="flex flex-wrap items-center gap-2">
              <Badge tone={STATUS_TONE[r.status]}>{r.status}</Badge>
              <span className="text-body text-foreground-100">
                {r.requester} · {r.requester_team}
              </span>
              <span className="text-caption text-foreground-500">
                {new Date(r.created_at).toLocaleString('ko-KR', {
                  month: 'numeric',
                  day: 'numeric',
                  hour: '2-digit',
                  minute: '2-digit',
                })}
              </span>
              {canClose && r.status === '요청됨' && (
                <button
                  type="button"
                  onClick={() => close.mutate(r.id)}
                  disabled={close.isPending}
                  className="ml-auto cursor-pointer text-caption text-foreground-400 transition hover:text-foreground-100"
                >
                  닫기
                </button>
              )}
            </div>
            {r.paragraph && (
              <p className="mt-2 text-caption text-foreground-500">관련 문단 · {r.paragraph}</p>
            )}
            <p className="mt-1 text-body leading-relaxed text-foreground-300">{r.message}</p>
          </li>
        ))}
      </ul>
    </section>
  )
}

export default ChangeRequestList
