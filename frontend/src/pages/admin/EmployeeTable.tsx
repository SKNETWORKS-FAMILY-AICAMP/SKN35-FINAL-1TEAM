import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query'
import { useState } from 'react'

import { errorMessage } from '../../api/client'
import {
  COMPANY_USERS_KEY,
  deleteUser,
  organizationQueries,
  USER_LEVEL_LABEL,
  resendAccountInvitation,
  updateUserDepartment,
  updateUserType,
  type CompanyUser,
  type UserLevel,
} from '../../api/organizations'
import Modal from '../../components/Modal'
import Pagination from '../../components/Pagination'
import SelectBox from '../../components/SelectBox'
import { useLogout } from '../../hooks/useAuth'
import { useDebouncedValue } from '../../hooks/useDebouncedValue'

const PAGE_SIZE = 20

// 저장 전까지 바꾼 값만 들고 있는다
interface RowChange {
  dept_id?: number
  user_type?: UserLevel
}

// 다른 쪽으로 넘겨도 저장할 수 있게 이름을 같이 들고 있는다
interface PendingChange extends RowChange {
  name: string
}

interface EmployeeTableProps {
  myUserId: number
  onNotify: (message: string) => void
}

// 부서·권한은 드롭다운으로 바꿔 두고 [수정]으로 바뀐 직원만 한꺼번에 저장한다
// 직원은 서버에서 한 쪽씩(이름순) 받는다. 바꾼 값은 직원 id 로 들고 있어 쪽을 넘겨도 남는다
function EmployeeTable({ myUserId, onNotify }: EmployeeTableProps) {
  const queryClient = useQueryClient()
  const { data: departments = [] } = useQuery(organizationQueries.departments())
  const [changes, setChanges] = useState<Record<number, PendingChange>>({})
  const [deptFilter, setDeptFilter] = useState('')
  const [keyword, setKeyword] = useState('')
  const [page, setPage] = useState(1)
  const q = useDebouncedValue(keyword.trim())
  const { data, isPending, isPlaceholderData } = useQuery(
    organizationQueries.users({
      page,
      size: PAGE_SIZE,
      q: q || undefined,
      dept_id: deptFilter === 'none' ? 'none' : deptFilter ? Number(deptFilter) : undefined,
    }),
  )
  const users = data?.users ?? []
  const total = data?.total ?? 0
  const [saveError, setSaveError] = useState('')
  const [deleting, setDeleting] = useState<CompanyUser | null>(null)
  const [deleteError, setDeleteError] = useState('')
  // 관리자 지정·본인 권한 변경은 저장 전에 한 번 더 확인한다
  const [confirming, setConfirming] = useState(false)
  const logoutNow = useLogout()

  const deptName = (deptId: number | null) =>
    departments.find((d) => d.dept_id === deptId)?.name ?? '부서 없음'

  // 원래 값으로 되돌리면 변경 목록에서 뺀다
  const setChange = (user: CompanyUser, next: RowChange) => {
    setChanges((prev) => {
      const merged: PendingChange = { ...prev[user.user_id], ...next, name: user.name }
      if (merged.dept_id === user.dept_id) delete merged.dept_id
      if (merged.user_type === user.user_type) delete merged.user_type
      const rest = { ...prev }
      delete rest[user.user_id]
      const changed = merged.dept_id !== undefined || merged.user_type !== undefined
      return changed ? { ...rest, [user.user_id]: merged } : rest
    })
  }

  // 직원 수·부서 인원이 바뀌는 작업 뒤에 둘 다 새로 받는다
  const refresh = () => {
    queryClient.invalidateQueries({ queryKey: COMPANY_USERS_KEY })
    queryClient.invalidateQueries({ queryKey: organizationQueries.departments().queryKey })
  }
  // 본인 권한이 바뀌면 내 정보도 새로 받는다 (ADMIN이 아니게 되면 AdminPage가 대시보드로 보냄)
  const refreshMe = () => queryClient.invalidateQueries({ queryKey: ['me'] })

  const saveMutation = useMutation({
    // 직원별 API 를 차례로 부르고, 실패한 직원은 변경 목록에 남긴다
    // 본인은 마지막에 저장한다 (먼저 강등되면 나머지 직원 저장이 권한 없음으로 실패함)
    mutationFn: async () => {
      const failed: Record<number, PendingChange> = {}
      const messages: string[] = []
      const entries = Object.entries(changes).sort(
        ([a], [b]) => Number(Number(a) === myUserId) - Number(Number(b) === myUserId),
      )
      for (const [id, change] of entries) {
        const userId = Number(id)
        try {
          if (change.dept_id !== undefined) await updateUserDepartment(userId, change.dept_id)
          if (change.user_type !== undefined) await updateUserType(userId, change.user_type)
        } catch (err) {
          failed[userId] = change
          messages.push(`${change.name}: ${errorMessage(err, '저장하지 못했습니다.')}`)
        }
      }
      return { total: Object.keys(changes).length, failed, messages }
    },
    onSuccess: ({ total, failed, messages }) => {
      refresh()
      if (changes[myUserId]?.user_type !== undefined && !failed[myUserId]) refreshMe()
      setChanges(failed)
      setSaveError(messages.join('\n'))
      const saved = total - messages.length
      if (saved > 0) onNotify(`직원 ${saved}명의 정보를 수정했습니다.`)
    },
  })

  const resendMutation = useMutation({
    mutationFn: (user: CompanyUser) => resendAccountInvitation(user.user_id),
    onSuccess: (_, user) => onNotify(`${user.name} 님에게 초대 메일을 다시 보냈습니다.`),
    onError: (err) =>
      onNotify(errorMessage(err, '초대 메일을 보내지 못했습니다. 잠시 후 다시 시도해 주세요.')),
  })

  const deleteMutation = useMutation({
    mutationFn: (user: CompanyUser) => deleteUser(user.user_id),
    onSuccess: (_, user) => {
      // 본인을 삭제하면 바로 로그인할 수 없으므로 로그인 화면으로 보낸다
      if (user.user_id === myUserId) {
        logoutNow()
        return
      }
      refresh()
      setChanges((prev) => {
        const rest = { ...prev }
        delete rest[user.user_id]
        return rest
      })
      setDeleting(null)
      onNotify(`${user.name} 님을 삭제했습니다.`)
    },
    onError: (err) =>
      setDeleteError(errorMessage(err, '직원을 삭제하지 못했습니다. 잠시 후 다시 시도해 주세요.')),
  })

  const changedCount = Object.keys(changes).length
  const adminPromotions = Object.values(changes).filter((c) => c.user_type === 'ADMIN')
  const myTypeChange = changes[myUserId]?.user_type
  // 본인을 ADMIN 아닌 권한으로 바꾸면 저장 후 회사 관리 화면을 쓸 수 없다
  const demotingMe = myTypeChange !== undefined && myTypeChange !== 'ADMIN'
  const needsConfirm = adminPromotions.length > 0 || demotingMe
  const save = () => {
    setSaveError('')
    setConfirming(false)
    saveMutation.mutate()
  }
  const totalPages = Math.max(1, Math.ceil(total / PAGE_SIZE))
  // 마지막 쪽의 직원을 지워 쪽 수가 줄면 새 마지막 쪽으로 옮긴다
  if (data && !isPlaceholderData && page > totalPages) setPage(totalPages)

  return (
    <div className="space-y-3">
      <div className="flex flex-wrap items-center justify-between gap-2">
        <div className="flex min-w-0 flex-1 flex-wrap items-center gap-2">
          <SelectBox
            compact
            wrapperClassName="block w-40"
            value={deptFilter}
            onChange={(e) => {
              setDeptFilter(e.target.value)
              setPage(1)
            }}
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
            onChange={(e) => {
              setKeyword(e.target.value)
              setPage(1)
            }}
            placeholder="이름 또는 이메일 검색"
            aria-label="직원 검색"
            className="h-8 w-full min-w-0 rounded-md border border-background-600/70 bg-background-800/50 px-3 text-small text-foreground-100 outline-none transition placeholder:text-foreground-600 focus:border-primary-500/60 sm:w-60"
          />
        </div>
        <div className="flex items-center gap-2">
          {changedCount > 0 && (
            <>
              <span className="text-small text-amber-300">{changedCount}명 변경됨</span>
              <button
                type="button"
                onClick={() => {
                  setChanges({})
                  setSaveError('')
                }}
                className="h-8 cursor-pointer whitespace-nowrap rounded-md border border-background-600/80 px-3 text-small text-foreground-300 transition hover:bg-background-800/60"
              >
                되돌리기
              </button>
            </>
          )}
          <button
            type="button"
            disabled={changedCount === 0 || saveMutation.isPending}
            onClick={() => (needsConfirm ? setConfirming(true) : save())}
            className="h-8 cursor-pointer whitespace-nowrap rounded-md bg-foreground-50 px-4 text-small font-medium text-background-950 transition hover:bg-foreground-100 disabled:cursor-default disabled:opacity-40"
          >
            {saveMutation.isPending ? '저장 중…' : '수정'}
          </button>
        </div>
      </div>

      {saveError && (
        <p className="whitespace-pre-line rounded-md border border-red-400/30 bg-red-400/10 px-3 py-2 text-small text-red-200">
          {saveError}
        </p>
      )}

      <div className="overflow-x-auto rounded-md border border-background-700/70">
        <table className="w-full min-w-[640px] text-left">
          <thead>
            <tr className="border-b border-background-700/70 text-caption text-foreground-500">
              <th className="px-4 py-2.5 font-normal">이름</th>
              <th className="px-4 py-2.5 font-normal">이메일</th>
              <th className="w-44 px-4 py-2.5 font-normal">부서</th>
              <th className="w-36 px-4 py-2.5 font-normal">권한</th>
              <th className="w-20 px-4 py-2.5" />
            </tr>
          </thead>
          <tbody className="divide-y divide-background-700/60">
            {users.map((user) => {
              const change = changes[user.user_id]
              const deptId = change?.dept_id ?? user.dept_id
              const userType = change?.user_type ?? user.user_type
              const isMe = user.user_id === myUserId
              return (
                <tr key={user.user_id} className={change ? 'bg-amber-400/5' : undefined}>
                  <td className="whitespace-nowrap px-4 py-2.5 text-body text-foreground-100">
                    {user.name}
                    {isMe && <span className="ml-1.5 text-caption text-foreground-500">나</span>}
                    {user.status === 'INVITED' && (
                      <span
                        title="초대 메일을 받았지만 아직 비밀번호를 정하지 않았습니다"
                        className="ml-1.5 rounded-full border border-amber-400/40 px-1.5 py-0.5 text-caption text-amber-300"
                      >
                        초대됨
                      </span>
                    )}
                  </td>
                  <td className="truncate px-4 py-2.5 text-small text-foreground-400">
                    {user.email}
                  </td>
                  <td className="px-4 py-2">
                    <SelectBox
                      compact
                      value={deptId ?? ''}
                      onChange={(e) => setChange(user, { dept_id: Number(e.target.value) })}
                      aria-label={`${user.name} 부서`}
                    >
                      {/* 부서 없음으로는 옮길 수 없다 (부서 삭제 때만 생긴다) */}
                      {deptId === null && (
                        <option value="" disabled>
                          {deptName(null)}
                        </option>
                      )}
                      {departments.map((d) => (
                        <option key={d.dept_id} value={d.dept_id}>
                          {d.name}
                        </option>
                      ))}
                    </SelectBox>
                  </td>
                  <td className="px-4 py-2">
                    {/* 관리자·본인도 바꿀 수 있다. 회사에 관리자가 1명만 남으면 서버가 거절한다 */}
                    <SelectBox
                      compact
                      value={userType}
                      onChange={(e) => setChange(user, { user_type: e.target.value as UserLevel })}
                      aria-label={`${user.name} 권한`}
                    >
                      <option value="LIMITED">{USER_LEVEL_LABEL.LIMITED}</option>
                      <option value="MANAGER">{USER_LEVEL_LABEL.MANAGER}</option>
                      <option value="ADMIN">{USER_LEVEL_LABEL.ADMIN}</option>
                    </SelectBox>
                  </td>
                  <td className="space-x-1.5 whitespace-nowrap px-4 py-2 text-right">
                    {user.status === 'INVITED' && (
                      <button
                        type="button"
                        disabled={resendMutation.isPending}
                        onClick={() => resendMutation.mutate(user)}
                        className="h-8 cursor-pointer whitespace-nowrap rounded-md border border-background-600/80 px-3 text-small text-foreground-300 transition hover:bg-background-800/60 disabled:cursor-default disabled:opacity-60"
                      >
                        재발송
                      </button>
                    )}
                    <button
                      type="button"
                      onClick={() => {
                        setDeleteError('')
                        setDeleting(user)
                      }}
                      className="h-8 cursor-pointer whitespace-nowrap rounded-md border border-background-600/80 px-3 text-small text-foreground-300 transition hover:border-red-400/50 hover:text-red-200"
                    >
                      삭제
                    </button>
                  </td>
                </tr>
              )
            })}
            {!isPending && users.length === 0 && (
              <tr>
                <td colSpan={5} className="px-4 py-6 text-center text-small text-foreground-500">
                  {q || deptFilter ? '조건에 맞는 직원이 없습니다.' : '직원이 없습니다.'}
                </td>
              </tr>
            )}
          </tbody>
        </table>
      </div>

      {total > 0 && (
        <div className="flex flex-wrap items-center justify-between gap-2">
          <span className="text-caption text-foreground-500">
            {total}명 중 {(page - 1) * PAGE_SIZE + 1}–{Math.min(page * PAGE_SIZE, total)}
          </span>
          <Pagination page={Math.min(page, totalPages)} totalPages={totalPages} onChange={setPage} />
        </div>
      )}

      {confirming && (
        <Modal title="권한을 변경할까요?" onClose={() => setConfirming(false)}>
          {adminPromotions.length > 0 && (
            <p className="text-body leading-relaxed text-foreground-300">
              {adminPromotions.map((c) => c.name).join(', ')} 님을 관리자로 지정합니다. 관리자는
              직원·부서와 다른 관리자의 권한까지 관리할 수 있습니다.
            </p>
          )}
          {demotingMe && myTypeChange && (
            <p className="mt-2 text-body leading-relaxed text-amber-200">
              본인 권한을 {USER_LEVEL_LABEL[myTypeChange]}(으)로 바꿉니다. 저장하면 회사 관리 화면을 더
              이상 쓸 수 없습니다. 회사에 다른 관리자가 없으면 바뀌지 않습니다.
            </p>
          )}
          <div className="mt-4 flex gap-2">
            <button
              type="button"
              disabled={saveMutation.isPending}
              onClick={save}
              className="h-9 flex-1 cursor-pointer whitespace-nowrap rounded-md bg-foreground-50 text-body font-semibold text-background-950 transition hover:bg-foreground-100 disabled:cursor-default disabled:opacity-60"
            >
              저장
            </button>
            <button
              type="button"
              onClick={() => setConfirming(false)}
              className="h-9 flex-1 cursor-pointer whitespace-nowrap rounded-md border border-background-600/80 text-body text-foreground-300 transition hover:bg-background-800/60"
            >
              취소
            </button>
          </div>
        </Modal>
      )}

      {deleting && (
        <Modal
          title={deleting.user_id === myUserId ? '내 계정을 삭제할까요?' : '직원을 삭제할까요?'}
          onClose={() => setDeleting(null)}
        >
          <p className="text-body leading-relaxed text-foreground-300">
            {deleting.user_id === myUserId
              ? '내 계정을 회사에서 삭제합니다. 삭제하면 바로 로그아웃되고 다시 로그인할 수 없습니다.'
              : `${deleting.name}(${deleting.email}) 님을 회사에서 삭제합니다. 삭제하면 바로 로그인할 수 없습니다.`}{' '}
            되돌릴 수 없으며, 참여 중인 모든 프로젝트에서 빠집니다. 어떤 프로젝트의 PM이거나 팀의
            마지막 PL이면 삭제되지 않습니다. 회사의 마지막 관리자도 삭제할 수 없습니다. 한
            프로젝트에서만 빼려면 그 프로젝트의 조직 관리에서 삭제하세요.
          </p>
          {deleteError && <p className="mt-2 text-small text-red-300">{deleteError}</p>}
          <div className="mt-4 flex gap-2">
            <button
              type="button"
              disabled={deleteMutation.isPending}
              onClick={() => deleteMutation.mutate(deleting)}
              className="h-9 flex-1 cursor-pointer whitespace-nowrap rounded-md bg-red-400/90 text-body font-semibold text-background-950 transition hover:bg-red-300 disabled:cursor-default disabled:opacity-60"
            >
              삭제
            </button>
            <button
              type="button"
              onClick={() => setDeleting(null)}
              className="h-9 flex-1 cursor-pointer whitespace-nowrap rounded-md border border-background-600/80 text-body text-foreground-300 transition hover:bg-background-800/60"
            >
              취소
            </button>
          </div>
        </Modal>
      )}
    </div>
  )
}

export default EmployeeTable
