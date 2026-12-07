import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query'
import { useState } from 'react'
import { Link, useNavigate, useParams } from 'react-router'

import { authQueries } from '../../api/auth'
import { errorMessage } from '../../api/client'
import {
  acceptMemberInvitation,
  acceptPLInvitation,
  declineInvitation,
  invitationQueries,
  type TeamCreateFromInvitation,
} from '../../api/project'
import ConfirmDialog from '../../components/ConfirmDialog'
import { useSelectProject } from '../../hooks/useAuth'
import TeamCreateForm from './TeamCreateForm'

// 초대받은 PL 은 "참여하기"를 누르면 팀 생성 화면이 열리고, 멤버는 바로 그 팀에 들어간다
function InvitationPage() {
  const { invitationId = '' } = useParams()
  const navigate = useNavigate()
  const queryClient = useQueryClient()
  const selectProject = useSelectProject()
  const { data: me } = useQuery(authQueries.me())
  const { data: invitations, isLoading } = useQuery(invitationQueries.mine())
  const [joining, setJoining] = useState(false)
  const [confirmDecline, setConfirmDecline] = useState(false)

  const invitation = invitations?.find((i) => i.invitation_id === Number(invitationId))

  const enterProject = () => {
    if (!invitation) return
    queryClient.invalidateQueries()
    selectProject(invitation.project_id)
    navigate('/dashboard', { replace: true })
  }

  const acceptPL = useMutation({
    mutationFn: (body: TeamCreateFromInvitation) =>
      acceptPLInvitation(invitation!.invitation_id, body),
    onSuccess: enterProject,
  })

  const acceptMember = useMutation({
    mutationFn: () => acceptMemberInvitation(invitation!.invitation_id),
    onSuccess: enterProject,
  })

  const decline = useMutation({
    mutationFn: () => declineInvitation(invitation!.invitation_id),
    onSuccess: () => {
      queryClient.invalidateQueries({ queryKey: invitationQueries.mine().queryKey })
      navigate('/dashboard', { replace: true })
    },
  })

  if (isLoading || !me) return null

  if (!invitation) {
    return (
      <section className="panel p-8 text-center">
        <h1 className="text-heading text-foreground-50">초대를 찾을 수 없습니다</h1>
        <p className="mt-2 text-body text-foreground-500">이미 수락했거나 취소된 초대입니다.</p>
        <Link
          to="/dashboard"
          className="mt-6 inline-flex h-10 items-center rounded-md bg-foreground-50 px-4 text-body font-medium text-background-950"
        >
          대시보드로 이동
        </Link>
      </section>
    )
  }

  const isPL = invitation.kind === 'PL'

  return (
    <div className="space-y-6">
      <section>
        <p className="overline">{isPL ? 'PL 초대' : '팀 초대'}</p>
        <h1 className="mt-3 text-[28px] font-light leading-tight text-foreground-50 md:text-[34px]">
          {invitation.project_name}
        </h1>
        <p className="mt-2 text-body leading-relaxed text-foreground-400">
          {isPL
            ? `${invitation.invited_by} PM이 이 프로젝트의 PL로 초대했습니다. 참여하면 팀을 만들고 팀원을 초대합니다.`
            : `${invitation.invited_by} PL이 ${invitation.team_name} 팀 멤버로 초대했습니다.`}
        </p>
      </section>

      {isPL && joining ? (
        <section className="panel p-6">
          <h2 className="text-title text-foreground-50">팀 만들기</h2>
          <p className="mt-1 text-small text-foreground-500">
            팀 설명과 키워드는 AI가 영향 팀을 판정할 때 프로젝트 초반의 주 근거가 됩니다.
          </p>
          <div className="mt-5">
            <TeamCreateForm
              myUserId={me.user_id}
              excludedUserIds={invitation.excluded_user_ids}
              submitting={acceptPL.isPending}
              error={acceptPL.error ? errorMessage(acceptPL.error, '팀을 만들지 못했습니다.') : ''}
              onSubmit={(body) => acceptPL.mutate(body)}
            />
          </div>
        </section>
      ) : (
        <section className="panel flex flex-wrap items-center justify-between gap-4 p-6">
          <div>
            <p className="text-subtitle text-foreground-100">
              {isPL ? 'PL로 참여' : `${invitation.team_name} 팀으로 참여`}
            </p>
            <p className="mt-1 text-small text-foreground-500">
              {isPL
                ? 'PL은 팀 생성, 팀원 초대, 문서별 승인 설정, 승인, 자기 문서 승인을 할 수 있습니다.'
                : '멤버는 파일 제출, 승인권자 선택, 영향 팀 추가·제외, 확인 응답, 변경 요청을 할 수 있습니다.'}
            </p>
            {acceptMember.error && (
              <p className="mt-2 text-small text-red-300">
                {errorMessage(acceptMember.error, '참여하지 못했습니다.')}
              </p>
            )}
          </div>
          <div className="flex gap-2">
            <button
              type="button"
              onClick={() => {
                decline.reset()
                setConfirmDecline(true)
              }}
              className="h-10 cursor-pointer whitespace-nowrap rounded-md border border-background-600/70 px-4 text-body text-foreground-300 transition hover:border-red-400/50 hover:text-red-300"
            >
              거절
            </button>
            <button
              type="button"
              disabled={acceptMember.isPending}
              onClick={() => (isPL ? setJoining(true) : acceptMember.mutate())}
              className="h-10 cursor-pointer whitespace-nowrap rounded-md bg-primary-500 px-5 text-body font-semibold text-background-950 transition hover:bg-primary-400 disabled:cursor-default disabled:opacity-60"
            >
              참여하기
            </button>
          </div>
        </section>
      )}

      {confirmDecline && (
        <ConfirmDialog
          title="초대 거절"
          confirmLabel="거절"
          danger
          pending={decline.isPending}
          error={decline.error ? errorMessage(decline.error, '초대를 거절하지 못했습니다.') : ''}
          onConfirm={() => decline.mutate()}
          onClose={() => setConfirmDecline(false)}
        >
          {invitation.project_name}
          {isPL ? ' PL 초대' : ` ${invitation.team_name} 팀 초대`}를 거절합니다. 다시 참여하려면 새
          초대를 받아야 합니다.
        </ConfirmDialog>
      )}
    </div>
  )
}

export default InvitationPage
