import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query'
import { useState, type FormEvent } from 'react'

import { errorMessage } from '../../api/client'
import {
  addProjectMembers,
  PROJECT_ROLE_LABEL,
  projectQueries,
  type AssignableRole,
} from '../../api/project'
import SelectBox from '../../components/SelectBox'
import { useCurrentUser } from '../../hooks/useAuth'
import { useUserSearch } from '../../hooks/useUserSearch'
import { inputClass, submitClass } from './formStyles'

interface AddMemberFormProps {
  // 팀 상세에서 열면 그 팀으로 고정한다
  teamId?: number
  onAdded?: () => void
}

function AddMemberForm({ teamId: fixedTeamId, onAdded }: AddMemberFormProps) {
  const queryClient = useQueryClient()
  const { project, teams } = useCurrentUser()
  const { data: members = [] } = useQuery(projectQueries.members(project.project_id))
  const isPM = project.my_role === 'PM'

  // PM 은 모든 팀, PL 은 자기 팀에만 추가할 수 있다
  const teamOptions = (
    isPM ? teams : teams.filter((t) => t.project_team_id === project.my_project_team_id)
  ).filter((t) => fixedTeamId === undefined || t.project_team_id === fixedTeamId)

  const [teamId, setTeamId] = useState('')
  const [userId, setUserId] = useState('')
  const [keyword, setKeyword] = useState('')
  // 이름·이메일로 서버에서 찾는다
  const {
    users,
    isPending: usersLoading,
    truncated,
  } = useUserSearch({ keyword, deptFilter: '' })
  const [role, setRole] = useState<AssignableRole>('MEMBER')
  const [error, setError] = useState('')

  const selectedTeamId =
    teamId || (teamOptions.length === 1 ? String(teamOptions[0].project_team_id) : '')
  const memberIds = new Set(members.map((m) => m.user_id))
  const candidates = users.filter((u) => !memberIds.has(u.user_id))

  const mutation = useMutation({
    mutationFn: () =>
      addProjectMembers(project.project_id, [
        {
          user_id: Number(userId),
          project_team_id: Number(selectedTeamId),
          role,
        },
      ]),
    onSuccess: () => {
      setUserId('')
      setRole('MEMBER')
      queryClient.invalidateQueries({ queryKey: ['projects', project.project_id] })
      onAdded?.()
    },
    onError: (err) =>
      setError(errorMessage(err, '멤버를 추가하지 못했습니다. 잠시 후 다시 시도해 주세요.')),
  })

  if (teamOptions.length === 0) {
    return <p className="text-body text-foreground-500">먼저 팀을 만들어 주세요.</p>
  }

  const handleSubmit = (e: FormEvent) => {
    e.preventDefault()
    if (!selectedTeamId) {
      setError('팀을 선택해 주세요.')
      return
    }
    if (!userId) {
      setError('추가할 직원을 선택해 주세요.')
      return
    }
    setError('')
    mutation.mutate()
  }

  return (
    <form onSubmit={handleSubmit} className="space-y-3" noValidate>
      {fixedTeamId === undefined && (
        <label className="block">
          <span className="mb-1.5 block text-small text-foreground-500">팀</span>
          <SelectBox
            value={selectedTeamId}
            onChange={(e) => setTeamId(e.target.value)}
            disabled={teamOptions.length === 1}
          >
            <option value="">팀 선택</option>
            {teamOptions.map((t) => (
              <option key={t.project_team_id} value={t.project_team_id}>
                {t.name}
              </option>
            ))}
          </SelectBox>
        </label>
      )}
      <label className="block">
        <span className="mb-1.5 block text-small text-foreground-500">직원</span>
        <input
          value={keyword}
          onChange={(e) => {
            setKeyword(e.target.value)
            setUserId('')
          }}
          placeholder="이름 또는 이메일로 찾기"
          aria-label="직원 검색"
          className={`${inputClass} mb-2`}
        />
        <SelectBox value={userId} onChange={(e) => setUserId(e.target.value)}>
          <option value="">
            {usersLoading
              ? '직원 목록을 불러오는 중…'
              : candidates.length === 0
                ? '추가할 수 있는 직원이 없습니다'
                : '직원 선택'}
          </option>
          {candidates.map((u) => (
            <option key={u.user_id} value={u.user_id}>
              {u.name} · {u.email}
            </option>
          ))}
        </SelectBox>
        {truncated && (
          <span className="mt-1.5 block text-caption text-foreground-500">
            결과가 많아 일부만 보입니다. 이름이나 이메일을 더 입력해 주세요.
          </span>
        )}
      </label>
      <div className="flex flex-wrap items-center gap-4">
        {(['MEMBER', 'PL'] as const).map((r) => (
          <label
            key={r}
            className="flex cursor-pointer items-center gap-2 text-body text-foreground-300"
          >
            <input
              type="radio"
              name="member-role"
              checked={role === r}
              onChange={() => setRole(r)}
              className="h-4 w-4 cursor-pointer accent-primary-500"
            />
            {PROJECT_ROLE_LABEL[r]}
          </label>
        ))}
      </div>
      {error && <p className="text-small text-red-300">{error}</p>}
      <button type="submit" disabled={mutation.isPending} className={`${submitClass} w-full`}>
        {mutation.isPending ? '추가하는 중…' : '멤버 추가'}
      </button>
    </form>
  )
}

export default AddMemberForm
