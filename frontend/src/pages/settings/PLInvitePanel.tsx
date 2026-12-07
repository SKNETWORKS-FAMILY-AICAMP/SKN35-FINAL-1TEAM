import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query'
import { useState } from 'react'

import { errorMessage } from '../../api/client'
import { cancelInvitation, invitationQueries } from '../../api/project'
import InvitePLForm from '../../components/InvitePLForm'
import { useCurrentUser } from '../../hooks/useAuth'

// PM 전용: PL 초대 보내기와 보낸 PL 초대 현황
function PLInvitePanel() {
  const queryClient = useQueryClient()
  const { user, project } = useCurrentUser()
  const { data: invitations = [] } = useQuery(invitationQueries.ofProject(project.project_id))
  const [cancelError, setCancelError] = useState('')
  const plInvitations = invitations.filter((i) => i.kind === 'PL')
  const isEnded = project.status === 'END'

  const cancel = useMutation({
    mutationFn: (invitationId: number) => cancelInvitation(project.project_id, invitationId),
    onSuccess: () => {
      setCancelError('')
      queryClient.invalidateQueries({
        queryKey: invitationQueries.ofProject(project.project_id).queryKey,
      })
    },
    onError: (err) => setCancelError(errorMessage(err, '초대를 취소하지 못했습니다.')),
  })

  return (
    <div className="grid grid-cols-1 items-start gap-4 lg:grid-cols-[minmax(0,1fr)_340px]">
      <div className="panel p-6">
        <h3 className="text-subtitle text-foreground-100">PL 초대 보내기</h3>
        <p className="mt-1 text-small text-foreground-500">
          PL은 초대를 수락하면서 팀 이름·설명·키워드를 입력해 팀을 만들고 팀원을 초대합니다.
        </p>
        <div className="mt-4">
          {isEnded ? (
            <p className="rounded-md border border-amber-400/25 bg-amber-400/10 px-4 py-3 text-small text-amber-200">
              종료된 프로젝트입니다. 프로젝트 설정에서 재개한 뒤에 초대할 수 있습니다.
            </p>
          ) : (
            <InvitePLForm projectId={project.project_id} myUserId={user.user_id} />
          )}
        </div>
      </div>

      <div className="panel p-6">
        <h3 className="text-subtitle text-foreground-100">
          보낸 PL 초대 <span className="text-foreground-500">{plInvitations.length}</span>
        </h3>
        {plInvitations.length === 0 ? (
          <p className="mt-4 text-small text-foreground-500">아직 보낸 초대가 없습니다.</p>
        ) : (
          <ul className="mt-3 max-h-[480px] divide-y divide-background-700/60 overflow-y-auto">
            {plInvitations.map((i) => (
              <li key={i.invitation_id} className="flex items-center gap-3 py-2.5">
                <span className="min-w-0 flex-1">
                  <span className="block truncate text-body text-foreground-200">{i.invitee_name}</span>
                  {i.team_name && (
                    <span className="block truncate text-caption text-foreground-500">{i.team_name}</span>
                  )}
                </span>
                <span
                  className={`text-caption ${i.status === 'ACCEPTED' ? 'text-accent-400' : 'text-amber-300'}`}
                >
                  {i.status === 'ACCEPTED' ? '팀 생성 완료' : '수락 대기'}
                </span>
                {i.status === 'PENDING' && (
                  <button
                    type="button"
                    disabled={cancel.isPending}
                    onClick={() => cancel.mutate(i.invitation_id)}
                    className="shrink-0 cursor-pointer whitespace-nowrap rounded-md border border-background-600/70 px-2 py-1 text-caption text-foreground-300 transition hover:border-red-400/50 hover:text-red-300 disabled:cursor-default disabled:opacity-50"
                  >
                    초대 취소
                  </button>
                )}
              </li>
            ))}
          </ul>
        )}
        {cancelError && <p className="mt-2 text-small text-red-300">{cancelError}</p>}
      </div>
    </div>
  )
}

export default PLInvitePanel
