import { useQuery } from '@tanstack/react-query'
import { Link } from 'react-router'

import { authQueries } from '../../api/auth'
import { PROJECT_CREATOR_LEVELS } from '../../api/organizations'
import { invitationQueries } from '../../api/project'
import InvitationList from '../InvitationList'

interface NoProjectScreenProps {
  onLogout: () => void
}

// 참여 중인 프로젝트가 없을 때. 받은 초대가 있으면 먼저 보여 주고, 생성 권한이 있으면 프로젝트를 만든다
function NoProjectScreen({ onLogout }: NoProjectScreenProps) {
  const { data: user } = useQuery(authQueries.me())
  const { data: invitations = [] } = useQuery(invitationQueries.mine())
  const canCreateProject = !!user && PROJECT_CREATOR_LEVELS.includes(user.user_type)
  const isAdmin = user?.user_type === 'ADMIN'
  const hasInvitations = invitations.length > 0

  return (
    <div className="flex min-h-screen flex-col items-center justify-center gap-3 px-4 py-12 text-center">
      <p className="overline">no project</p>
      <h1 className="text-[24px] font-light text-foreground-50">
        {hasInvitations
          ? '받은 초대가 있습니다'
          : canCreateProject
            ? '첫 프로젝트를 만들어 주세요'
            : '참여 중인 프로젝트가 없습니다'}
      </h1>
      <p className="text-body text-foreground-500">
        {hasInvitations
          ? '초대를 수락하면 프로젝트에 참여합니다. PL 초대는 참여하면서 팀을 만듭니다.'
          : canCreateProject
            ? '프로젝트를 만들면 PM이 되어 PL을 초대할 수 있습니다.'
            : 'PM이나 PL에게 초대를 요청해 주세요.'}
      </p>

      {hasInvitations && (
        <div className="mt-4 w-full max-w-[420px] text-left">
          <InvitationList />
        </div>
      )}

      {canCreateProject && (
        <Link
          to="/projects/new"
          className="mt-4 flex h-10 items-center gap-1.5 rounded-md bg-foreground-50 px-5 text-body font-medium text-background-950 transition hover:bg-foreground-100"
        >
          <i className="ri-add-line text-subtitle" /> 새 프로젝트 만들기
        </Link>
      )}

      {isAdmin && (
        <Link
          to="/admin"
          className="flex h-10 items-center gap-1.5 rounded-md border border-background-600/80 px-5 text-body text-foreground-100 transition hover:bg-background-800/60"
        >
          <i className="ri-building-line text-subtitle" /> 회사 관리 (부서 · 직원)
        </Link>
      )}

      <button
        type="button"
        onClick={onLogout}
        className="mt-4 h-9 cursor-pointer rounded-md border border-background-600/80 px-4 text-body text-foreground-200 transition hover:bg-background-800/60"
      >
        로그아웃
      </button>
    </div>
  )
}

export default NoProjectScreen
