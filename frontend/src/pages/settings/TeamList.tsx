import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query'
import { useState } from 'react'

import { errorMessage } from '../../api/client'
import {
  PROJECT_ROLE_LABEL,
  projectQueries,
  updateProjectMember,
  type AssignableRole,
  type ProjectMember,
} from '../../api/project'
import Badge from '../../components/Badge'
import { useCurrentUser } from '../../hooks/useAuth'

function TeamList() {
  const queryClient = useQueryClient()
  const { project, teams } = useCurrentUser()
  const { data: members = [] } = useQuery(projectQueries.members(project.project_id))
  const [error, setError] = useState('')
  const isPM = project.my_role === 'PM'
  const isPL = project.my_role === 'PL'

  const roleMutation = useMutation({
    mutationFn: ({ memberId, role }: { memberId: number; role: AssignableRole }) =>
      updateProjectMember(project.project_id, memberId, role),
    onSuccess: () => {
      setError('')
      queryClient.invalidateQueries({ queryKey: ['projects', project.project_id] })
    },
    onError: (err) => setError(errorMessage(err, 'PL 권한을 바꾸지 못했습니다.')),
  })

  // PL 권한 부여·해제: PM 은 모든 팀, PL 은 자기 팀 멤버 (팀의 마지막 PL 은 백엔드가 막는다)
  const canChangeRole = (m: ProjectMember) =>
    m.role !== 'PM' && (isPM || (isPL && m.project_team_id === project.my_project_team_id))

  if (teams.length === 0) {
    return (
      <p className="rounded-md border border-background-700/70 px-4 py-6 text-center text-body text-foreground-500">
        아직 팀이 없습니다.
        {isPM ? ' 아래에서 PL을 초대하면 PL이 팀을 만듭니다.' : ' PL이 팀을 만들면 표시됩니다.'}
      </p>
    )
  }

  return (
    <div className="space-y-3">
      {error && <p className="text-small text-red-300">{error}</p>}
      <div className="grid grid-cols-1 gap-3 md:grid-cols-2">
        {teams.map((team) => {
          const teamMembers = members.filter((m) => m.project_team_id === team.project_team_id)

          return (
            <div key={team.project_team_id} className="panel p-5">
              <div className="min-w-0">
                <p className="truncate text-subtitle text-foreground-50">{team.name}</p>
                <p className="mt-0.5 text-small text-foreground-500">
                  PL {team.pls.map((pl) => pl.name).join(', ') || '-'} · {team.member_count}명
                </p>
                {team.description && (
                  <p className="mt-2 text-small text-foreground-400">{team.description}</p>
                )}
                {team.keywords.length > 0 && (
                  <div className="mt-2 flex flex-wrap gap-1.5">
                    {team.keywords.map((k) => (
                      <Badge key={k}>{k}</Badge>
                    ))}
                  </div>
                )}
              </div>
              <ul className="mt-4 divide-y divide-background-700/60">
                {teamMembers.map((m) => (
                  <li key={m.project_member_id} className="flex items-center gap-3 py-2.5">
                    <span className="flex h-7 w-7 shrink-0 items-center justify-center rounded-full border border-primary-500/25 bg-primary-500/10 text-small text-primary-200">
                      {m.name.slice(0, 1)}
                    </span>
                    <span className="min-w-0 flex-1">
                      <span className="block truncate text-body text-foreground-100">
                        {m.name}
                      </span>
                      <span className="block truncate text-caption text-foreground-500">
                        {m.email}
                      </span>
                    </span>
                    <Badge tone={m.role === 'PL' ? 'primary' : undefined}>
                      {PROJECT_ROLE_LABEL[m.role]}
                    </Badge>
                    {canChangeRole(m) && (
                      <button
                        type="button"
                        disabled={roleMutation.isPending}
                        onClick={() =>
                          roleMutation.mutate({
                            memberId: m.project_member_id,
                            role: m.role === 'PL' ? 'MEMBER' : 'PL',
                          })
                        }
                        className="shrink-0 cursor-pointer whitespace-nowrap rounded-md border border-background-600/70 px-2 py-1 text-caption text-foreground-300 transition hover:border-primary-500/50 hover:text-foreground-100 disabled:cursor-default disabled:opacity-50"
                      >
                        {m.role === 'PL' ? 'PL 해제' : 'PL 지정'}
                      </button>
                    )}
                  </li>
                ))}
              </ul>
            </div>
          )
        })}
      </div>
    </div>
  )
}

export default TeamList
