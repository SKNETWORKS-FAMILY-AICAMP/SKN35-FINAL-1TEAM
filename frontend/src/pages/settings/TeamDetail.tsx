import { useMutation, useQueryClient } from '@tanstack/react-query'
import { useState } from 'react'

import { errorMessage } from '../../api/client'
import {
  cancelInvitation,
  deleteProjectMember,
  deleteProjectTeam,
  invitationQueries,
  PROJECT_ROLE_LABEL,
  updateProjectMember,
  type AssignableRole,
  type Invitation,
  type ProjectMember,
  type ProjectTeam,
} from '../../api/project'
import Badge from '../../components/Badge'
import ConfirmDialog from '../../components/ConfirmDialog'
import Modal from '../../components/Modal'
import AddMemberForm from './AddMemberForm'
import TeamEditForm from './TeamEditForm'

const smallButtonClass =
  'shrink-0 cursor-pointer whitespace-nowrap rounded-md border border-background-600/70 px-2 py-1 text-caption text-foreground-300 transition disabled:cursor-default disabled:opacity-50'

// 이 인원보다 많으면 멤버 검색칸을 보여준다
const MEMBER_SEARCH_THRESHOLD = 8

interface TeamDetailProps {
  team: ProjectTeam
  members: ProjectMember[]
  invites: Invitation[]
  // PM 은 모든 팀, PL 은 자기 팀을 관리한다 (팀의 마지막 PL 해제·삭제는 백엔드가 막는다)
  canManage: boolean
  // 팀 삭제는 PM 만
  canDelete: boolean
  // 종료된 프로젝트는 멤버 추가 불가
  canAdd: boolean
}

// 고른 팀의 설명·키워드·멤버. 멤버 추가는 이 팀으로 고정된 모달에서 한다
function TeamDetail({ team, members, invites, canManage, canDelete, canAdd }: TeamDetailProps) {
  const queryClient = useQueryClient()
  const [editing, setEditing] = useState(false)
  const [adding, setAdding] = useState(false)
  const [deleting, setDeleting] = useState<ProjectMember | null>(null)
  const [deletingTeam, setDeletingTeam] = useState(false)
  const [keyword, setKeyword] = useState('')
  const [error, setError] = useState('')
  const projectId = team.project_id

  const refresh = () => queryClient.invalidateQueries({ queryKey: ['projects', projectId] })

  const roleMutation = useMutation({
    mutationFn: ({ memberId, role }: { memberId: number; role: AssignableRole }) =>
      updateProjectMember(projectId, memberId, role),
    onSuccess: () => {
      setError('')
      refresh()
    },
    onError: (err) => setError(errorMessage(err, 'PL 권한을 바꾸지 못했습니다.')),
  })

  const deleteMutation = useMutation({
    mutationFn: (memberId: number) => deleteProjectMember(projectId, memberId),
    onSuccess: () => {
      setDeleting(null)
      refresh()
    },
  })

  // 삭제된 팀은 목록에서 빠지므로 TeamsTab 이 다른 팀을 고른다
  const deleteTeamMutation = useMutation({
    mutationFn: () => deleteProjectTeam(projectId, team.project_team_id),
    onSuccess: () => {
      setDeletingTeam(false)
      refresh()
      queryClient.invalidateQueries({ queryKey: invitationQueries.ofProject(projectId).queryKey })
    },
  })

  const cancelMutation = useMutation({
    mutationFn: (invitationId: number) => cancelInvitation(projectId, invitationId),
    onSuccess: () => {
      setError('')
      queryClient.invalidateQueries({ queryKey: invitationQueries.ofProject(projectId).queryKey })
    },
    onError: (err) => setError(errorMessage(err, '초대를 취소하지 못했습니다.')),
  })

  const q = keyword.trim()
  // PL 을 먼저, 그다음 이름순
  const shownMembers = members
    .filter((m) => !q || m.name.includes(q) || m.email.includes(q))
    .sort((a, b) => Number(b.role === 'PL') - Number(a.role === 'PL') || a.name.localeCompare(b.name))

  if (editing) {
    return (
      <div className="panel p-6">
        <h3 className="mb-4 text-subtitle text-foreground-100">팀 정보 수정</h3>
        <TeamEditForm team={team} onDone={() => setEditing(false)} />
      </div>
    )
  }

  return (
    <div className="panel min-w-0 p-6">
      <div className="flex flex-wrap items-start gap-3">
        <div className="min-w-0 flex-1">
          <h3 className="truncate text-title text-foreground-50">{team.name}</h3>
          <p className="mt-0.5 text-small text-foreground-500">
            PL {team.pls.map((pl) => pl.name).join(', ') || '-'} · {team.member_count}명
          </p>
        </div>
        {(canManage || canDelete) && (
          <div className="flex shrink-0 gap-2">
            <button
              type="button"
              onClick={() => setEditing(true)}
              className="h-9 cursor-pointer whitespace-nowrap rounded-md border border-background-600/70 px-3 text-small text-foreground-300 transition hover:border-primary-500/50 hover:text-foreground-100"
            >
              <i className="ri-pencil-line mr-1" />
              팀 정보 수정
            </button>
            {canAdd && (
              <button
                type="button"
                onClick={() => setAdding(true)}
                className="h-9 cursor-pointer whitespace-nowrap rounded-md bg-foreground-50 px-3 text-small font-medium text-background-950 transition hover:bg-foreground-100"
              >
                <i className="ri-user-add-line mr-1" />
                멤버 추가
              </button>
            )}
            {canDelete && (
              <button
                type="button"
                onClick={() => {
                  deleteTeamMutation.reset()
                  setDeletingTeam(true)
                }}
                className="h-9 cursor-pointer whitespace-nowrap rounded-md border border-background-600/70 px-3 text-small text-foreground-300 transition hover:border-red-400/50 hover:text-red-300"
              >
                <i className="ri-delete-bin-line mr-1" />
                팀 삭제
              </button>
            )}
          </div>
        )}
      </div>

      <div className="mt-4 space-y-2">
        <p className="text-small text-foreground-400">
          {team.description ?? <span className="text-foreground-600">팀 설명이 없습니다.</span>}
        </p>
        {team.keywords.length > 0 ? (
          <div className="flex flex-wrap gap-1.5">
            {team.keywords.map((k) => (
              <Badge key={k}>{k}</Badge>
            ))}
          </div>
        ) : (
          <p className="text-small text-amber-300">
            키워드가 없습니다. 키워드는 영향 팀 판정의 주 근거입니다.
          </p>
        )}
      </div>

      <div className="mt-6 flex flex-wrap items-center justify-between gap-2 border-t border-background-700/60 pt-4">
        <p className="text-subtitle text-foreground-100">
          멤버 <span className="text-foreground-500">{members.length}</span>
        </p>
        {members.length > MEMBER_SEARCH_THRESHOLD && (
          <input
            value={keyword}
            onChange={(e) => setKeyword(e.target.value)}
            placeholder="이름 또는 이메일 검색"
            aria-label="멤버 검색"
            className="h-8 w-full rounded-md border border-background-600/70 bg-background-800/50 px-3 text-small text-foreground-100 outline-none transition placeholder:text-foreground-600 focus:border-primary-500/60 sm:w-56"
          />
        )}
      </div>
      {error && <p className="mt-2 text-small text-red-300">{error}</p>}

      <ul className="mt-2 divide-y divide-background-700/60">
        {shownMembers.map((m) => (
          <li key={m.project_member_id} className="flex items-center gap-3 py-2.5">
            <span className="flex h-7 w-7 shrink-0 items-center justify-center rounded-full border border-primary-500/25 bg-primary-500/10 text-small text-primary-200">
              {m.name.slice(0, 1)}
            </span>
            <span className="min-w-0 flex-1">
              <span className="block truncate text-body text-foreground-100">{m.name}</span>
              <span className="block truncate text-caption text-foreground-500">{m.email}</span>
            </span>
            <Badge tone={m.role === 'PL' ? 'primary' : undefined}>{PROJECT_ROLE_LABEL[m.role]}</Badge>
            {canManage && m.role !== 'PM' && (
              <>
                <button
                  type="button"
                  disabled={roleMutation.isPending}
                  onClick={() =>
                    roleMutation.mutate({
                      memberId: m.project_member_id,
                      role: m.role === 'PL' ? 'MEMBER' : 'PL',
                    })
                  }
                  className={`${smallButtonClass} hover:border-primary-500/50 hover:text-foreground-100`}
                >
                  {m.role === 'PL' ? 'PL 해제' : 'PL 지정'}
                </button>
                <button
                  type="button"
                  onClick={() => {
                    deleteMutation.reset()
                    setDeleting(m)
                  }}
                  aria-label={`${m.name} 삭제`}
                  className={`${smallButtonClass} hover:border-red-400/50 hover:text-red-300`}
                >
                  삭제
                </button>
              </>
            )}
          </li>
        ))}
        {shownMembers.length === 0 && (
          <li className="py-6 text-center text-small text-foreground-500">
            {q ? '검색 결과가 없습니다.' : '아직 멤버가 없습니다.'}
          </li>
        )}
        {!q &&
          invites.map((i) => (
            <li key={`invite-${i.invitation_id}`} className="flex items-center gap-3 py-2.5">
              <span className="flex h-7 w-7 shrink-0 items-center justify-center rounded-full border border-dashed border-background-500 text-small text-foreground-500">
                {i.invitee_name.slice(0, 1)}
              </span>
              <span className="min-w-0 flex-1 truncate text-body text-foreground-400">
                {i.invitee_name}
              </span>
              <Badge tone="warning">초대 대기</Badge>
              {canManage && (
                <button
                  type="button"
                  disabled={cancelMutation.isPending}
                  onClick={() => cancelMutation.mutate(i.invitation_id)}
                  className={`${smallButtonClass} hover:border-red-400/50 hover:text-red-300`}
                >
                  초대 취소
                </button>
              )}
            </li>
          ))}
      </ul>

      {adding && (
        <Modal title={`${team.name} 멤버 추가`} onClose={() => setAdding(false)}>
          <AddMemberForm teamId={team.project_team_id} onAdded={() => setAdding(false)} />
        </Modal>
      )}

      {deleting && (
        <ConfirmDialog
          title="멤버 삭제"
          confirmLabel="삭제"
          danger
          pending={deleteMutation.isPending}
          error={
            deleteMutation.error ? errorMessage(deleteMutation.error, '멤버를 삭제하지 못했습니다.') : ''
          }
          onConfirm={() => deleteMutation.mutate(deleting.project_member_id)}
          onClose={() => setDeleting(null)}
        >
          <span className="text-foreground-100">{deleting.name}</span>님을 프로젝트에서 뺍니다. 제출·승인
          기록은 그대로 남고, 다시 추가하거나 초대하면 참여할 수 있습니다.
        </ConfirmDialog>
      )}

      {deletingTeam && (
        <ConfirmDialog
          title="팀 삭제"
          confirmLabel="삭제"
          danger
          pending={deleteTeamMutation.isPending}
          error={
            deleteTeamMutation.error
              ? errorMessage(deleteTeamMutation.error, '팀을 삭제하지 못했습니다.')
              : ''
          }
          onConfirm={() => deleteTeamMutation.mutate()}
          onClose={() => setDeletingTeam(false)}
        >
          <span className="text-foreground-100">{team.name}</span> 팀을 삭제합니다. PL·멤버{' '}
          {team.member_count}명이 프로젝트에서 빠지고 대기 중 초대는 취소됩니다. 팀 문서와 제출·승인
          기록은 그대로 남습니다.
        </ConfirmDialog>
      )}
    </div>
  )
}

export default TeamDetail
