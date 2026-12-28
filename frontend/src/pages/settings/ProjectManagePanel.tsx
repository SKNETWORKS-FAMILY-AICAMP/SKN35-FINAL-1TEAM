import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query'
import { useState, type FormEvent } from 'react'
import { useNavigate } from 'react-router'

import { errorMessage } from '../../api/client'
import { PROJECT_CREATOR_LEVELS } from '../../api/organizations'
import {
  PROJECT_ROLE_LABEL,
  projectQueries,
  updateProject,
  updateProjectPM,
} from '../../api/project'
import ConfirmDialog from '../../components/ConfirmDialog'
import SelectBox from '../../components/SelectBox'
import { useCurrentUser } from '../../hooks/useAuth'
import { useUserSearch } from '../../hooks/useUserSearch'
import { inputClass, submitClass } from './formStyles'

const MAX_PROJECT_NAME = 100

// PM: 프로젝트 이름 변경, PM 넘기기 (종료·재개는 ProjectStatusButton)
// 회사 ADMIN(PM 아님): PM 넘기기만 (PM 이 퇴사·부재일 때 대신 지정)
function ProjectManagePanel() {
  const queryClient = useQueryClient()
  const navigate = useNavigate()
  const { user, project, teams } = useCurrentUser()
  const { data: members = [] } = useQuery(projectQueries.members(project.project_id))
  const isPM = project.my_role === 'PM'
  const currentPM = members.find((m) => m.role === 'PM')

  const [name, setName] = useState(project.name)
  const [nameError, setNameError] = useState('')
  const [nameSaved, setNameSaved] = useState(false)
  const [pmUserId, setPmUserId] = useState('')
  const [pmKeyword, setPmKeyword] = useState('')
  // PM 은 프로젝트를 만들 수 있는 MANAGER·ADMIN 만 (서버에서 권한으로 거른다)
  const { users, truncated } = useUserSearch({
    keyword: pmKeyword,
    deptFilter: '',
    userTypes: PROJECT_CREATOR_LEVELS,
  })
  const [pmError, setPmError] = useState('')
  const [confirmPM, setConfirmPM] = useState(false)

  const rename = useMutation({
    mutationFn: () => updateProject(project.project_id, { name: name.trim() }),
    onSuccess: () => {
      setNameError('')
      setNameSaved(true)
      queryClient.invalidateQueries({ queryKey: ['projects'] })
    },
    onError: (err) => setNameError(errorMessage(err, '이름을 바꾸지 못했습니다.')),
  })

  const transferPM = useMutation({
    mutationFn: () => updateProjectPM(project.project_id, Number(pmUserId)),
    onSuccess: () => {
      queryClient.invalidateQueries({ predicate: (q) => q.queryKey[0] !== 'me' })
      // PM 이 넘기면 이 프로젝트에서 빠지므로 프로젝트를 다시 고르게 한다
      if (isPM) {
        navigate('/dashboard', { replace: true })
        return
      }
      setConfirmPM(false)
      setPmUserId('')
    },
  })

  const handleRename = (e: FormEvent) => {
    e.preventDefault()
    setNameSaved(false)
    if (!name.trim()) {
      setNameError('프로젝트 이름을 입력해 주세요.')
      return
    }
    rename.mutate()
  }

  const memberOf = (userId: number) => members.find((m) => m.user_id === userId)
  const teamName = (teamId: number | null) =>
    teams.find((t) => t.project_team_id === teamId)?.name ?? ''
  // 비밀번호를 아직 안 정한(초대 상태) 직원은 로그인할 수 없어 제외. 지금 PM 도 제외 (ADMIN 은 본인 지정 가능)
  const candidates = users.filter(
    (u) =>
      u.status !== 'INVITED' &&
      u.user_id !== currentPM?.user_id &&
      (!isPM || u.user_id !== user.user_id),
  )
  const pmTarget = candidates.find((u) => u.user_id === Number(pmUserId))
  const pmTargetMember = pmTarget && memberOf(pmTarget.user_id)

  const openPMConfirm = () => {
    if (!pmTarget) {
      setPmError('새 PM을 선택해 주세요.')
      return
    }
    setPmError('')
    transferPM.reset()
    setConfirmPM(true)
  }

  return (
    <div className="panel space-y-6 p-6">
      <div>
        <h3 className="text-subtitle text-foreground-100">프로젝트 관리</h3>
        <p className="mt-1 text-small text-foreground-500">
          {isPM
            ? 'PM만 이름을 바꾸고 PM을 넘길 수 있습니다.'
            : '회사 관리자는 PM을 다른 직원에게 넘길 수 있습니다. 이름 변경·종료는 PM만 할 수 있습니다.'}
        </p>
      </div>

      {isPM && (
        <form onSubmit={handleRename} className="space-y-2" noValidate>
          <span className="block text-small text-foreground-500">프로젝트 이름</span>
          <div className="flex gap-2">
            <input
              value={name}
              onChange={(e) => {
                setName(e.target.value)
                setNameSaved(false)
                setNameError('')
              }}
              maxLength={MAX_PROJECT_NAME}
              aria-label="프로젝트 이름"
              className={inputClass}
            />
            <button
              type="submit"
              disabled={rename.isPending || !name.trim() || name.trim() === project.name}
              className={submitClass}
            >
              {rename.isPending ? '저장 중…' : '저장'}
            </button>
          </div>
          {!name.trim() && (
            <p className="text-small text-foreground-500">프로젝트 이름은 비워 둘 수 없습니다.</p>
          )}
          {nameError && <p className="text-small text-red-300">{nameError}</p>}
          {nameSaved && !nameError && (
            <p className="text-small text-accent-400">이름을 바꿨습니다.</p>
          )}
        </form>
      )}

      <div className={`space-y-2 ${isPM ? 'border-t border-background-700/60 pt-5' : ''}`}>
        <span className="block text-small text-foreground-500">PM 넘기기</span>
        <p className="text-small text-foreground-500">
          MANAGER·ADMIN 권한 직원에게만 넘길 수 있습니다. 넘기면{' '}
          {isPM ? '내 PM 권한이 사라지고' : '지금 PM은'} 이 프로젝트에서 빠집니다. 팀에 속한 사람은
          팀에서 빠져 PM이 되고, 팀의 마지막 PL은 고를 수 없습니다.
        </p>
        <input
          value={pmKeyword}
          onChange={(e) => {
            setPmKeyword(e.target.value)
            setPmUserId('')
          }}
          placeholder="이름 또는 이메일로 찾기"
          aria-label="새 PM 검색"
          className={inputClass}
        />
        <div className="flex gap-2">
          <SelectBox
            wrapperClassName="block min-w-0 flex-1"
            value={pmUserId}
            onChange={(e) => {
              setPmUserId(e.target.value)
              setPmError('')
            }}
            aria-label="새 PM"
          >
            <option value="">
              {candidates.length === 0 ? 'PM으로 지정할 수 있는 직원이 없습니다' : '새 PM 선택'}
            </option>
            {candidates.map((u) => {
              const member = memberOf(u.user_id)
              return (
                <option key={u.user_id} value={u.user_id}>
                  {u.name} · {member ? `${teamName(member.project_team_id)} ${PROJECT_ROLE_LABEL[member.role]}` : '프로젝트 밖'}
                </option>
              )
            })}
          </SelectBox>
          <button type="button" onClick={openPMConfirm} className={submitClass}>
            넘기기
          </button>
        </div>
        {truncated && (
          <p className="text-caption text-foreground-500">
            결과가 많아 일부만 보입니다. 이름이나 이메일을 더 입력해 주세요.
          </p>
        )}
        {pmError && <p className="text-small text-red-300">{pmError}</p>}
      </div>

      {confirmPM && pmTarget && (
        <ConfirmDialog
          title="PM 넘기기"
          confirmLabel="PM 넘기기"
          danger
          pending={transferPM.isPending}
          error={transferPM.error ? errorMessage(transferPM.error, 'PM을 넘기지 못했습니다.') : ''}
          onConfirm={() => transferPM.mutate()}
          onClose={() => setConfirmPM(false)}
        >
          <p>
            <span className="text-foreground-100">{pmTarget.name}</span>님이 새 PM이 됩니다.
            {pmTargetMember?.project_team_id != null &&
              ` ${teamName(pmTargetMember.project_team_id)} 팀에서는 빠집니다.`}
          </p>
          <p className="mt-2">
            {isPM
              ? '나는 이 프로젝트에서 빠지며, 다시 참여하려면 새 PM의 초대를 받아야 합니다.'
              : `${currentPM ? `지금 PM(${currentPM.name})은` : '지금 PM은'} 이 프로젝트에서 빠집니다.`}
          </p>
        </ConfirmDialog>
      )}
    </div>
  )
}

export default ProjectManagePanel
