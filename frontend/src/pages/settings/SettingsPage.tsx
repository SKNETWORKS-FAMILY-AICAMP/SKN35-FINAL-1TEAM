import { useSearchParams } from 'react-router'

import { formatDate, PROJECT_STATUS_LABEL } from '../../api/project'
import { useCurrentUser } from '../../hooks/useAuth'
import PLInvitePanel from './PLInvitePanel'
import ProjectManagePanel from './ProjectManagePanel'
import ProjectStatusButton from './ProjectStatusButton'
import TeamsTab from './TeamsTab'

type SettingsTab = 'teams' | 'invite' | 'project'

// adminToo: 회사 ADMIN 은 PM 이 아니어도 볼 수 있다 (PM 넘기기만 가능)
const TABS: {
  key: SettingsTab
  label: string
  pmOnly: boolean
  adminToo?: boolean
}[] = [
  { key: 'teams', label: '팀 · 멤버', pmOnly: false },
  { key: 'invite', label: 'PL 초대', pmOnly: true },
  { key: 'project', label: '프로젝트 설정', pmOnly: true, adminToo: true },
]

// 조직 관리: 탭으로 나눠 팀이 많아져도 한 화면에서 고르고 관리한다. 탭은 주소(?tab=)에 남는다
function SettingsPage() {
  const { user, project } = useCurrentUser()
  const [params, setParams] = useSearchParams()
  const isPM = project.my_role === 'PM'
  const isAdmin = user.user_type === 'ADMIN'
  const isEnded = project.status === 'END'

  const tabs = TABS.filter((t) => isPM || !t.pmOnly || (isAdmin && t.adminToo))
  const tab = tabs.find((t) => t.key === params.get('tab'))?.key ?? 'teams'

  // 탭을 바꾸면 팀 선택(?team=)은 지운다
  const selectTab = (key: SettingsTab) =>
    setParams(key === 'teams' ? {} : { tab: key }, { replace: true })

  return (
    <div className="mx-auto w-full max-w-[1120px] space-y-8 pb-16">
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

      {tabs.length > 1 && (
        <div className="flex flex-wrap items-center justify-between gap-3">
          <div
            role="tablist"
            aria-label="조직 관리"
            className="inline-flex flex-wrap items-center gap-1 rounded-full border border-background-700/70 bg-background-900/60 p-1"
          >
            {tabs.map((t) => (
              <button
                key={t.key}
                type="button"
                role="tab"
                aria-selected={tab === t.key}
                onClick={() => selectTab(t.key)}
                className={`h-8 cursor-pointer whitespace-nowrap rounded-full px-4 text-small transition ${tab === t.key ? 'bg-foreground-50 text-background-950' : 'text-foreground-400 hover:text-foreground-100'}`}
              >
                {t.label}
              </button>
            ))}
          </div>
          {/* 종료는 되돌리기 어려운 동작이라 관리 박스와 떼어 오른쪽 위에 따로 둔다 */}
          {tab === 'project' && isPM && <ProjectStatusButton />}
        </div>
      )}

      {isEnded && tab === 'teams' && (
        <p className="rounded-md border border-amber-400/25 bg-amber-400/10 px-4 py-3 text-small text-amber-200">
          종료된 프로젝트입니다. 멤버 추가와 PL 초대는 프로젝트를 재개한 뒤에 할 수 있습니다.
        </p>
      )}

      <section role="tabpanel">
        {tab === 'teams' && <TeamsTab />}
        {tab === 'invite' && <PLInvitePanel />}
        {tab === 'project' && <ProjectManagePanel />}
      </section>

    </div>
  )
}

export default SettingsPage
