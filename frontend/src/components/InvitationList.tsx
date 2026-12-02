import { useQuery } from '@tanstack/react-query'
import { Link } from 'react-router'

import { invitationQueries } from '../api/project'

interface InvitationListProps {
  onNavigate?: () => void
}

// 나에게 온 수락 전 초대. 누르면 초대 화면(PL 은 팀 생성)으로 간다
function InvitationList({ onNavigate }: InvitationListProps) {
  const { data: invitations = [] } = useQuery(invitationQueries.mine())

  if (invitations.length === 0) return null

  return (
    <ul className="space-y-1.5">
      {invitations.map((i) => (
        <li key={i.invitation_id}>
          <Link
            to={`/invitations/${i.invitation_id}`}
            onClick={onNavigate}
            className="flex items-center gap-2.5 rounded-md border border-primary-500/30 bg-primary-500/[0.06] px-3 py-2.5 text-left transition hover:border-primary-500/50"
          >
            <i className="ri-mail-open-line text-subtitle text-primary-300" />
            <span className="min-w-0 flex-1">
              <span className="block truncate text-body text-foreground-100">{i.project_name}</span>
              <span className="block truncate text-caption text-foreground-500">
                {i.kind === 'PL' ? 'PL 초대 · 참여하면 팀을 만듭니다' : `${i.team_name} 팀 초대`}
              </span>
            </span>
            <i className="ri-arrow-right-s-line text-foreground-500" />
          </Link>
        </li>
      ))}
    </ul>
  )
}

export default InvitationList
