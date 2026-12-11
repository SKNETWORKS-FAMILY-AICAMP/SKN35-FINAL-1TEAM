import { useQuery } from '@tanstack/react-query'
import { useState } from 'react'
import { useSearchParams } from 'react-router'

import { invitationQueries, projectQueries } from '../../api/project'
import { useCurrentUser } from '../../hooks/useAuth'
import TeamDetail from './TeamDetail'

// 왼쪽 팀 목록 + 오른쪽 고른 팀 상세. 고른 팀은 주소(?team=)에 남는다
function TeamsTab() {
  const { project, teams } = useCurrentUser()
  const [params, setParams] = useSearchParams()
  const [keyword, setKeyword] = useState('')
  const { data: members = [] } = useQuery(projectQueries.members(project.project_id))
  const isPM = project.my_role === 'PM'
  const isPL = project.my_role === 'PL'
  // 대기 중인 팀원 초대 (PM 은 모든 팀, PL 은 자기 팀 것만 받는다)
  const { data: invitations = [] } = useQuery({
    ...invitationQueries.ofProject(project.project_id),
    enabled: isPM || isPL,
  })

  if (teams.length === 0) {
    return (
      <p className="rounded-md border border-background-700/70 px-4 py-10 text-center text-body text-foreground-500">
        아직 팀이 없습니다.
        {isPM ? ' PL 초대 탭에서 PL을 초대하면 PL이 팀을 만듭니다.' : ' PL이 팀을 만들면 표시됩니다.'}
      </p>
    )
  }

  const pm = members.find((m) => m.role === 'PM')
  const pendingInvites = invitations.filter((i) => i.kind === 'MEMBER' && i.status === 'PENDING')
  const q = keyword.trim()
  const shownTeams = teams.filter(
    (t) => !q || t.name.includes(q) || t.keywords.some((k) => k.includes(q)),
  )
  const selected =
    teams.find((t) => t.project_team_id === Number(params.get('team'))) ??
    teams.find((t) => t.project_team_id === project.my_project_team_id) ??
    teams[0]

  const selectTeam = (teamId: number) =>
    setParams(
      (prev) => {
        const next = new URLSearchParams(prev)
        next.set('team', String(teamId))
        return next
      },
      { replace: true },
    )

  return (
    <div className="grid grid-cols-1 items-start gap-4 lg:grid-cols-[280px_minmax(0,1fr)]">
      <aside className="panel p-3 lg:sticky lg:top-20">
        <input
          value={keyword}
          onChange={(e) => setKeyword(e.target.value)}
          placeholder="팀 이름·키워드 검색"
          aria-label="팀 검색"
          className="h-9 w-full rounded-md border border-background-600/70 bg-background-800/50 px-3 text-small text-foreground-100 outline-none transition placeholder:text-foreground-600 focus:border-primary-500/60"
        />
        {pm && (
          <p className="mt-3 px-2 text-caption text-foreground-500">
            PM <span className="text-foreground-300">{pm.name}</span> · 팀 소속 없음
          </p>
        )}
        <p className="mt-3 px-2 text-caption text-foreground-500">팀 {teams.length}</p>
        <ul className="mt-1 max-h-[240px] space-y-0.5 overflow-y-auto lg:max-h-[calc(100vh-260px)]">
          {shownTeams.map((t) => {
            const active = t.project_team_id === selected.project_team_id
            const inviteCount = pendingInvites.filter(
              (i) => i.project_team_id === t.project_team_id,
            ).length
            return (
              <li key={t.project_team_id}>
                <button
                  type="button"
                  onClick={() => selectTeam(t.project_team_id)}
                  aria-current={active ? 'true' : undefined}
                  className={`flex w-full cursor-pointer items-center gap-2 rounded-md px-2 py-2 text-left transition ${active ? 'bg-background-700/70' : 'hover:bg-background-800/60'}`}
                >
                  <span className="min-w-0 flex-1">
                    <span
                      className={`block truncate text-body ${active ? 'text-foreground-50' : 'text-foreground-200'}`}
                    >
                      {t.name}
                      {t.project_team_id === project.my_project_team_id && (
                        <span className="ml-1.5 text-caption text-primary-300">내 팀</span>
                      )}
                    </span>
                    <span className="block truncate text-caption text-foreground-500">
                      PL {t.pls.map((pl) => pl.name).join(', ') || '-'}
                    </span>
                  </span>
                  {inviteCount > 0 && (
                    <span className="text-caption text-amber-300" title="초대 대기">
                      +{inviteCount}
                    </span>
                  )}
                  <span className="text-caption text-foreground-500">{t.member_count}명</span>
                </button>
              </li>
            )
          })}
          {shownTeams.length === 0 && (
            <li className="px-2 py-4 text-center text-small text-foreground-500">
              검색 결과가 없습니다.
            </li>
          )}
        </ul>
      </aside>

      <TeamDetail
        key={selected.project_team_id}
        team={selected}
        members={members.filter((m) => m.project_team_id === selected.project_team_id)}
        invites={pendingInvites.filter((i) => i.project_team_id === selected.project_team_id)}
        canManage={isPM || (isPL && selected.project_team_id === project.my_project_team_id)}
        canDelete={isPM}
        canAdd={project.status !== 'END'}
      />
    </div>
  )
}

export default TeamsTab
