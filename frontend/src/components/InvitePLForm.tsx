import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query'
import { useState } from 'react'

import { errorMessage } from '../api/client'
import { organizationQueries } from '../api/organizations'
import { invitationQueries, invitePLs, projectQueries } from '../api/project'
import SelectBox from './SelectBox'
import UserMetaBadges from './UserMetaBadges'

interface InvitePLFormProps {
  projectId: number
  myUserId: number
  submitLabel?: string
  onInvited?: (count: number) => void
}

// PM 은 PL 만 초대한다. PL 은 초대를 수락하면서 자기 팀을 만들고 팀원을 초대한다 (기획서 4-1)
function InvitePLForm({ projectId, myUserId, submitLabel = 'PL 초대 보내기', onInvited }: InvitePLFormProps) {
  const queryClient = useQueryClient()
  const { data: users = [] } = useQuery(organizationQueries.users())
  const { data: departments = [] } = useQuery(organizationQueries.departments())
  const { data: members = [] } = useQuery(projectQueries.members(projectId))
  const { data: invitations = [] } = useQuery(invitationQueries.ofProject(projectId))
  const [keyword, setKeyword] = useState('')
  const [deptFilter, setDeptFilter] = useState('')
  const [selected, setSelected] = useState<number[]>([])
  const [error, setError] = useState('')

  // 이미 프로젝트에 있거나 초대 대기 중인 사람은 고를 수 없다
  const memberIds = new Set(members.map((m) => m.user_id))
  const invitedIds = new Set(
    invitations.filter((i) => i.status === 'PENDING').map((i) => i.invitee_user_id),
  )
  const deptName = (deptId: number | null) =>
    departments.find((d) => d.dept_id === deptId)?.name ?? '부서 없음'
  const q = keyword.trim()
  const candidates = users.filter(
    (u) =>
      u.user_id !== myUserId &&
      !memberIds.has(u.user_id) &&
      (!deptFilter ||
        (deptFilter === 'none' ? u.dept_id === null : u.dept_id === Number(deptFilter))) &&
      (!q || u.name.includes(q) || u.email.includes(q) || deptName(u.dept_id).includes(q)),
  )

  const invite = useMutation({
    mutationFn: () => invitePLs(projectId, selected),
    onSuccess: () => {
      queryClient.invalidateQueries({ queryKey: invitationQueries.ofProject(projectId).queryKey })
      onInvited?.(selected.length)
      setSelected([])
    },
    onError: (err) => setError(errorMessage(err, '초대를 보내지 못했습니다.')),
  })

  const toggle = (userId: number) =>
    setSelected((prev) =>
      prev.includes(userId) ? prev.filter((id) => id !== userId) : [...prev, userId],
    )

  return (
    <div className="space-y-3">
      {/* 고른 직원은 필터·검색을 바꿔도 그대로 남는다 */}
      <div className="flex flex-wrap gap-2">
        <SelectBox
          wrapperClassName="block w-40"
          value={deptFilter}
          onChange={(e) => setDeptFilter(e.target.value)}
          aria-label="부서 필터"
        >
          <option value="">전체 부서</option>
          {departments.map((d) => (
            <option key={d.dept_id} value={d.dept_id}>
              {d.name}
            </option>
          ))}
          <option value="none">부서 없음</option>
        </SelectBox>
        <input
          value={keyword}
          onChange={(e) => setKeyword(e.target.value)}
          placeholder="이름, 이메일 또는 부서 검색"
          className="h-10 min-w-0 flex-1 rounded-md border border-background-600/70 bg-background-800/50 px-3 text-body text-foreground-100 outline-none transition placeholder:text-foreground-600 focus:border-primary-500/60"
        />
      </div>
      <ul className="max-h-[260px] divide-y divide-background-700/60 overflow-y-auto rounded-md border border-background-700/70">
        {candidates.length === 0 && (
          <li className="px-3 py-4 text-center text-small text-foreground-500">
            초대할 수 있는 직원이 없습니다.
          </li>
        )}
        {candidates.map((u) => {
          const pending = invitedIds.has(u.user_id)
          return (
            <li key={u.user_id}>
              <label
                className={`flex items-center gap-3 px-3 py-2.5 ${pending ? 'cursor-default opacity-60' : 'cursor-pointer hover:bg-background-800/50'}`}
              >
                <input
                  type="checkbox"
                  disabled={pending}
                  checked={selected.includes(u.user_id)}
                  onChange={() => toggle(u.user_id)}
                  className="h-4 w-4 cursor-pointer accent-primary-500"
                />
                <span className="min-w-0 flex-1">
                  <span className="block truncate text-body text-foreground-100">{u.name}</span>
                  <span className="block truncate text-caption text-foreground-500">{u.email}</span>
                </span>
                <UserMetaBadges user={u} />
                {pending && <span className="text-caption text-foreground-500">초대 대기</span>}
              </label>
            </li>
          )
        })}
      </ul>
      {error && <p className="text-small text-red-300">{error}</p>}
      <button
        type="button"
        disabled={selected.length === 0 || invite.isPending}
        onClick={() => invite.mutate()}
        className="h-10 w-full cursor-pointer whitespace-nowrap rounded-md bg-foreground-50 text-body font-medium text-background-950 transition hover:bg-foreground-100 disabled:cursor-default disabled:opacity-40"
      >
        {invite.isPending
          ? '보내는 중…'
          : selected.length > 0
            ? `${submitLabel} (${selected.length}명)`
            : submitLabel}
      </button>
    </div>
  )
}

export default InvitePLForm
