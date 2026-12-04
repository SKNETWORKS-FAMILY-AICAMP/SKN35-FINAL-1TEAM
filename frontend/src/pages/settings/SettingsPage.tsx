import { useQuery } from '@tanstack/react-query'
import { Link } from 'react-router'

import DepartmentsPanel from '../../components/DepartmentsPanel'
import InvitePLForm from '../../components/InvitePLForm'
import { formatDate, invitationQueries, PROJECT_STATUS_LABEL } from '../../api/project'
import { useCurrentUser } from '../../hooks/useAuth'
import AddMemberForm from './AddMemberForm'
import TeamList from './TeamList'

function SettingsPage() {
  const { user, project } = useCurrentUser()
  const isPM = project.my_role === 'PM'
  const { data: invitations = [] } = useQuery({
    ...invitationQueries.ofProject(project.project_id),
    enabled: isPM,
  })
  const plInvitations = invitations.filter((i) => i.kind === 'PL')
  // PL 은 자기 팀에만 PL·멤버를 추가할 수 있다
  const canAddMembers = isPM || project.my_role === 'PL'

  return (
    <div className="mx-auto w-full max-w-[1120px] space-y-12 pb-16">
      <section className="animate-fade-up">
        <p className="overline">
          조직 관리 · {PROJECT_STATUS_LABEL[project.status]} · {formatDate(project.created_at)} 시작
        </p>
        <h1 className="mt-4 text-[30px] font-light leading-[1.15] tracking-[-0.03em] text-foreground-50 md:text-[38px]">
          {project.name}
        </h1>
        <p className="mt-3 max-w-xl text-lead leading-[1.8] text-foreground-400">
          PM은 PL을 초대하고, PL은 초대를 수락하면서 자기 팀을 만들어 팀원을 초대합니다. 팀은 영향 팀
          알림의 단위이고, 제출자는 PM과 자기 팀 PL 중 1명을 승인권자로 고릅니다.
        </p>
      </section>

      <section className="space-y-4">
        <h2 className="text-heading text-foreground-50">팀 · 멤버</h2>
        <TeamList />
      </section>

      {canAddMembers && (
        <section className="grid grid-cols-1 gap-4 lg:grid-cols-2">
          {isPM && (
            <div className="panel p-6">
              <h3 className="text-subtitle text-foreground-100">PL 초대</h3>
              <p className="mt-1 text-small text-foreground-500">
                PL은 초대를 수락하면서 팀 이름·설명·키워드를 입력해 팀을 만듭니다.
              </p>
              <div className="mt-4">
                <InvitePLForm projectId={project.project_id} myUserId={user.user_id} />
              </div>
              {plInvitations.length > 0 && (
                <ul className="mt-4 divide-y divide-background-700/60 border-t border-background-700/60">
                  {plInvitations.map((i) => (
                    <li key={i.invitation_id} className="flex items-center justify-between py-2.5">
                      <span className="text-body text-foreground-200">{i.invitee_name}</span>
                      <span
                        className={`text-caption ${i.status === 'ACCEPTED' ? 'text-accent-400' : 'text-amber-300'}`}
                      >
                        {i.status === 'ACCEPTED' ? '팀 생성 완료' : '수락 대기'}
                      </span>
                    </li>
                  ))}
                </ul>
              )}
            </div>
          )}
          {canAddMembers && (
            <div className="panel p-6">
              <h3 className="text-subtitle text-foreground-100">멤버 추가</h3>
              <p className="mt-1 text-small text-foreground-500">
                {isPM
                  ? '모든 팀에 PL·멤버를 추가할 수 있습니다. PL은 팀 문서의 승인권자입니다.'
                  : '내 팀에 PL·팀원을 추가할 수 있습니다. PL은 팀 문서의 승인권자입니다.'}
              </p>
              <div className="mt-4">
                <AddMemberForm />
              </div>
            </div>
          )}
        </section>
      )}

      <section className="space-y-4">
        <h2 className="text-heading text-foreground-50">회사 부서</h2>
        <p className="text-small text-foreground-500">
          직원은 가입할 때 이 목록에서 부서를 고릅니다.
          {user.user_type === 'ADMIN' ? (
            <>
              {' '}
              <Link to="/admin" className="text-primary-300 underline-offset-2 hover:underline">
                회사 관리
              </Link>
              에서 부서와 직원을 관리합니다.
            </>
          ) : (
            ' 부서 등록은 회사 관리자만 할 수 있습니다.'
          )}
        </p>
        <DepartmentsPanel canCreate={false} />
      </section>
    </div>
  )
}

export default SettingsPage
