import { useSearchParams } from 'react-router'

import { useCurrentUser } from '../../hooks/useAuth'
import PLInvitePanel from './PLInvitePanel'
import ProjectManagePanel from './ProjectManagePanel'
import ProjectStatusButton from './ProjectStatusButton'
import TeamsTab from './TeamsTab'
import Page from '../../components/Page'
import SegmentedTabs from '../../components/SegmentedTabs'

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
    <Page title="조직 관리">
      {tabs.length > 1 && (
        <div className="flex flex-wrap items-center justify-between gap-3">
          <SegmentedTabs
            items={tabs.map((t) => ({ id: t.key, label: t.label }))}
            value={tab}
            onChange={selectTab}
            label="조직 관리"
          />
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
    </Page>
  )
}

export default SettingsPage
