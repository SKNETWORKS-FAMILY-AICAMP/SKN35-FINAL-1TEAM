import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query'
import { useState } from 'react'

import { errorMessage } from '../../api/client'
import {
  cancelSubmission,
  changeApprover,
  type DocumentReview,
} from '../../api/documents'
import { projectQueries } from '../../api/project'
import Badge from '../../components/Badge'
import Modal from '../../components/Modal'
import SelectBox from '../../components/SelectBox'
import { useCurrentUser } from '../../hooks/useAuth'

interface SubmitterPanelProps {
  review: DocumentReview
  onNotify: (message: string) => void
}

// 제출 뒤 승인 대기 중에도 승인권자를 바꾸거나 제출을 취소할 수 있다 (기획서 4-1 "PM이 없을 때"). 제출 수정은 없다: 취소 후 다시 제출
function SubmitterPanel({ review, onNotify }: SubmitterPanelProps) {
  const queryClient = useQueryClient()
  const { project } = useCurrentUser()
  const { data: candidates } = useQuery(projectQueries.approvers(project.project_id))
  const [approverId, setApproverId] = useState('')
  const [cancelOpen, setCancelOpen] = useState(false)
  const [error, setError] = useState('')

  const refresh = () => Promise.all([
    queryClient.invalidateQueries({ queryKey: ['documents'] }),
    queryClient.invalidateQueries({ queryKey: ['notifications'] }),
    queryClient.invalidateQueries({ predicate: (q) => q.queryKey.includes('approvals') || q.queryKey.includes('overview') }),
  ])

  const changeMutation = useMutation({
    mutationFn: () => changeApprover(review.approvalId, Number(approverId)),
    onSuccess: async () => {
      await refresh()
      setApproverId('')
      onNotify('승인권자를 바꿨습니다. 새 승인권자에게 승인 요청 알림이 갑니다.')
    },
    onError: (err) => setError(errorMessage(err, '승인권자를 바꾸지 못했습니다.')),
  })

  const cancelMutation = useMutation({
    mutationFn: () => cancelSubmission(review.approvalId),
    onSuccess: async () => {
      await refresh()
      setCancelOpen(false)
      onNotify('제출을 취소했습니다. 승인권자에게 간 요청도 함께 취소됩니다.')
    },
    onError: (err) => setError(errorMessage(err, '제출을 취소하지 못했습니다.')),
  })

  const approvers = (candidates?.approvers ?? []).filter((a) => review.approverUserId != null ? a.user_id !== review.approverUserId : a.name !== review.approver)

  if (review.status !== 'PENDING') {
    return (
      <section className="panel p-5 md:p-6">
        <h2 className="text-subtitle font-semibold text-foreground-50">내 제출</h2>
        <p className="mt-2 text-body text-foreground-400">
          {review.status === 'CANCELED'
            ? '제출을 취소했습니다. 다시 올리려면 문서 업로드에서 새로 올려 주세요.'
            : review.status === 'REJECTED'
              ? '반려된 제출입니다. 사유를 확인하고 처음부터 다시 제출하세요.'
              : '승인되어 HEAD에 반영되었습니다.'}
        </p>
      </section>
    )
  }

  return (
    <section className="panel p-5 md:p-6">
      <div className="flex flex-wrap items-center justify-between gap-2">
        <div>
          <h2 className="text-subtitle font-semibold text-foreground-50">내 제출</h2>
          <p className="mt-1 text-small text-foreground-500">승인 대기 중입니다.</p>
        </div>
        <Badge tone="warning" icon="ri-time-line">
          {review.candidateVersion} 승인 대기
        </Badge>
      </div>

      <div className="mt-4 grid grid-cols-1 gap-4 border-t border-background-700/60 pt-4 lg:grid-cols-3">
        <div className="lg:col-span-2">
          <p className="text-small text-foreground-400">
            승인권자 <span className="text-foreground-100">{review.approver}</span>
          </p>
          {approvers.length > 0 ? (
            <div className="mt-2 flex flex-wrap gap-2">
              <SelectBox
                wrapperClassName="block min-w-[200px] flex-1"
                value={approverId}
                onChange={(e) => setApproverId(e.target.value)}
                aria-label="새 승인권자"
              >
                <option value="">다른 승인권자 선택</option>
                {approvers.map((a) => (
                  <option key={a.project_member_id} value={a.user_id}>
                    {a.name} · {a.is_pm ? 'PM' : 'PL'}
                  </option>
                ))}
              </SelectBox>
              <button
                type="button"
                disabled={!approverId || changeMutation.isPending}
                onClick={() => changeMutation.mutate()}
                className="h-10 cursor-pointer whitespace-nowrap rounded-md bg-foreground-50 px-4 text-body font-medium text-background-950 transition hover:bg-foreground-100 disabled:cursor-default disabled:opacity-40"
              >
                승인권자 변경
              </button>
            </div>
          ) : (
            <p className="mt-2 text-caption text-foreground-500">
              바꿀 수 있는 승인권자가 없습니다.
            </p>
          )}
        </div>

        <div className="flex flex-col justify-end gap-2">
          <button
            type="button"
            onClick={() => setCancelOpen(true)}
            className="flex h-10 cursor-pointer items-center justify-center gap-1.5 whitespace-nowrap rounded-md border border-background-600/80 text-body text-foreground-200 transition hover:border-red-400/50 hover:text-red-200"
          >
            <i className="ri-close-circle-line text-subtitle" /> 제출 취소
          </button>
        </div>
      </div>
      {error && <p className="mt-2 text-small text-red-300">{error}</p>}

      {cancelOpen && (
        <Modal title="제출을 취소할까요?" onClose={() => setCancelOpen(false)}>
          <p className="text-body leading-relaxed text-foreground-300">
            {review.name} {review.candidateVersion} 승인 요청이 취소되고, 이 문서에 다른 사람이
            제출할 수 있게 됩니다. HEAD {review.headVersion}은 그대로 남습니다.
          </p>
          <div className="mt-4 flex gap-2">
            <button
              type="button"
              disabled={cancelMutation.isPending}
              onClick={() => cancelMutation.mutate()}
              className="h-9 flex-1 cursor-pointer whitespace-nowrap rounded-md bg-red-400/90 text-body font-semibold text-background-950 transition hover:bg-red-300"
            >
              제출 취소
            </button>
            <button
              type="button"
              onClick={() => setCancelOpen(false)}
              className="h-9 flex-1 cursor-pointer whitespace-nowrap rounded-md border border-background-600/80 text-body text-foreground-300 transition hover:bg-background-800/60"
            >
              그대로 두기
            </button>
          </div>
        </Modal>
      )}
    </section>
  )
}

export default SubmitterPanel
