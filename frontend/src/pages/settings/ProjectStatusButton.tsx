import { useMutation, useQueryClient } from '@tanstack/react-query'
import { useState } from 'react'

import { errorMessage } from '../../api/client'
import { updateProject, type ProjectStatus } from '../../api/project'
import ConfirmDialog from '../../components/ConfirmDialog'
import { useCurrentUser } from '../../hooks/useAuth'

// PM 전용: 프로젝트 종료(빨간 버튼)·재개. 종료하면 PL 초대·멤버 추가·초대 수락이 막힌다
function ProjectStatusButton() {
  const queryClient = useQueryClient()
  const { project } = useCurrentUser()
  const [confirming, setConfirming] = useState(false)
  const isEnded = project.status === 'END'

  const changeStatus = useMutation({
    mutationFn: (status: ProjectStatus) => updateProject(project.project_id, { status }),
    onSuccess: () => {
      setConfirming(false)
      queryClient.invalidateQueries({ queryKey: ['projects'] })
    },
  })

  return (
    <>
      <button
        type="button"
        onClick={() => {
          changeStatus.reset()
          setConfirming(true)
        }}
        className={`h-9 shrink-0 cursor-pointer whitespace-nowrap rounded-md px-4 text-small font-medium transition ${
          isEnded
            ? 'border border-background-600/70 text-foreground-200 hover:border-primary-500/50 hover:text-foreground-50'
            : 'bg-red-500/90 text-foreground-50 hover:bg-red-500'
        }`}
      >
        <i className={`${isEnded ? 'ri-play-circle-line' : 'ri-stop-circle-line'} mr-1`} />
        {isEnded ? '프로젝트 재개' : '프로젝트 종료'}
      </button>

      {confirming && (
        <ConfirmDialog
          title={isEnded ? '프로젝트 재개' : '프로젝트 종료'}
          confirmLabel={isEnded ? '재개' : '종료'}
          danger={!isEnded}
          pending={changeStatus.isPending}
          error={changeStatus.error ? errorMessage(changeStatus.error, '상태를 바꾸지 못했습니다.') : ''}
          onConfirm={() => changeStatus.mutate(isEnded ? 'START' : 'END')}
          onClose={() => setConfirming(false)}
        >
          {isEnded
            ? `${project.name}을(를) 다시 진행 중으로 바꿉니다. PL 초대와 멤버 추가를 다시 할 수 있습니다.`
            : `${project.name}을(를) 종료합니다. 문서와 기록은 그대로 남고, PL 초대·멤버 추가·초대 수락만 막힙니다. 언제든 재개할 수 있습니다.`}
        </ConfirmDialog>
      )}
    </>
  )
}

export default ProjectStatusButton
