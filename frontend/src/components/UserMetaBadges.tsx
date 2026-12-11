import { useQuery } from '@tanstack/react-query'

import { organizationQueries, USER_LEVEL_LABEL, type CompanyUser } from '../api/organizations'

// 직원 선택 목록에서 이름 옆에 부서·시스템 권한을 보여준다 (PL 초대, 팀원 초대)
function UserMetaBadges({ user }: { user: Pick<CompanyUser, 'dept_id' | 'user_type'> }) {
  const { data: departments = [] } = useQuery(organizationQueries.departments())
  const deptName = departments.find((d) => d.dept_id === user.dept_id)?.name ?? '부서 없음'

  return (
    <span className="flex shrink-0 items-center gap-1.5 text-caption">
      <span className="rounded-full border border-background-600/70 px-2 py-0.5 text-foreground-300">
        {deptName}
      </span>
      <span
        className={`rounded-full border px-2 py-0.5 ${user.user_type === 'LIMITED' ? 'border-background-600/70 text-foreground-500' : 'border-primary-500/40 text-primary-300'}`}
      >
        {USER_LEVEL_LABEL[user.user_type]}
      </span>
    </span>
  )
}

export default UserMetaBadges
