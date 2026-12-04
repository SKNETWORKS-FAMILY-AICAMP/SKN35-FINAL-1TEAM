import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query'
import { useState, type FormEvent } from 'react'

import { errorMessage } from '../../api/client'
import {
  deleteDepartment,
  organizationQueries,
  updateDepartment,
  type Department,
} from '../../api/organizations'
import DepartmentsPanel from '../../components/DepartmentsPanel'
import Modal from '../../components/Modal'

// backend/app/organizations/schemas.py 의 DepartmentUpdateRequest
const MAX_NAME_LENGTH = 50
const MAX_DESCRIPTION_LENGTH = 255

const inputClass =
  'h-10 w-full rounded-md border border-background-600/70 bg-background-800/50 px-3 text-body text-foreground-100 outline-none transition focus:border-primary-500/60'

interface DepartmentManagerProps {
  onNotify: (message: string) => void
}

// 부서 목록에 수정·삭제를 붙이고, 추가는 DepartmentsPanel 의 입력 폼을 그대로 쓴다
function DepartmentManager({ onNotify }: DepartmentManagerProps) {
  const queryClient = useQueryClient()
  const { data: departments = [] } = useQuery(organizationQueries.departments())
  const { data: users = [] } = useQuery(organizationQueries.users())
  const [editing, setEditing] = useState<Department | null>(null)
  const [deleting, setDeleting] = useState<Department | null>(null)
  const [deleteError, setDeleteError] = useState('')

  const deleteMutation = useMutation({
    mutationFn: (dept: Department) => deleteDepartment(dept.dept_id),
    onSuccess: (_, dept) => {
      // 소속 직원의 부서가 비므로 직원 목록도 다시 불러온다
      queryClient.invalidateQueries({ queryKey: organizationQueries.departments().queryKey })
      queryClient.invalidateQueries({ queryKey: organizationQueries.users().queryKey })
      setDeleting(null)
      onNotify(`${dept.name} 부서를 삭제했습니다.`)
    },
    onError: (err) =>
      setDeleteError(errorMessage(err, '부서를 삭제하지 못했습니다. 잠시 후 다시 시도해 주세요.')),
  })

  const memberCount = (deptId: number) => users.filter((u) => u.dept_id === deptId).length

  return (
    <div className="space-y-4">
      {departments.length > 0 && (
        <ul className="divide-y divide-background-700/70 rounded-md border border-background-700/70">
          {departments.map((dept) => (
            <li key={dept.dept_id} className="flex items-center gap-3 px-4 py-3">
              <span className="min-w-0 flex-1">
                <span className="text-lead text-foreground-100">{dept.name}</span>
                <span className="ml-2 text-small text-foreground-600">
                  {memberCount(dept.dept_id)}명
                </span>
                {dept.description && (
                  <span className="block truncate text-small text-foreground-500">
                    {dept.description}
                  </span>
                )}
              </span>
              <button
                type="button"
                onClick={() => setEditing(dept)}
                className="h-8 cursor-pointer whitespace-nowrap rounded-md border border-background-600/80 px-3 text-small text-foreground-200 transition hover:bg-background-800/60"
              >
                수정
              </button>
              <button
                type="button"
                onClick={() => {
                  setDeleteError('')
                  setDeleting(dept)
                }}
                className="h-8 cursor-pointer whitespace-nowrap rounded-md border border-background-600/80 px-3 text-small text-foreground-300 transition hover:border-red-400/50 hover:text-red-200"
              >
                삭제
              </button>
            </li>
          ))}
        </ul>
      )}

      {/* 목록은 위에서 보여 주므로 추가 폼만 쓴다 */}
      <DepartmentsPanel canCreate hideList />

      {editing && (
        <DepartmentEditModal
          department={editing}
          onClose={() => setEditing(null)}
          onSaved={(dept) => {
            setEditing(null)
            onNotify(`${dept.name} 부서를 수정했습니다.`)
          }}
        />
      )}

      {deleting && (
        <Modal title="부서를 삭제할까요?" onClose={() => setDeleting(null)}>
          <p className="text-body leading-relaxed text-foreground-300">
            {deleting.name} 부서를 삭제합니다.
            {memberCount(deleting.dept_id) > 0 &&
              ` 소속 직원 ${memberCount(deleting.dept_id)}명은 부서 없음으로 바뀝니다.`}{' '}
            같은 이름으로 다시 추가하면 부서가 복구됩니다.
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

interface DepartmentEditModalProps {
  department: Department
  onClose: () => void
  onSaved: (department: Department) => void
}

function DepartmentEditModal({ department, onClose, onSaved }: DepartmentEditModalProps) {
  const queryClient = useQueryClient()
  const [name, setName] = useState(department.name)
  const [description, setDescription] = useState(department.description ?? '')
  const [error, setError] = useState('')

  const mutation = useMutation({
    mutationFn: () =>
      updateDepartment(department.dept_id, {
        name: name.trim(),
        description: description.trim(),
      }),
    onSuccess: (updated) => {
      queryClient.invalidateQueries({ queryKey: organizationQueries.departments().queryKey })
      onSaved(updated)
    },
    onError: (err) =>
      setError(errorMessage(err, '부서를 수정하지 못했습니다. 잠시 후 다시 시도해 주세요.')),
  })

  const handleSubmit = (e: FormEvent) => {
    e.preventDefault()
    if (!name.trim() || !description.trim()) {
      setError('부서 이름과 설명을 입력해 주세요.')
      return
    }
    setError('')
    mutation.mutate()
  }

  return (
    <Modal title="부서 수정" onClose={onClose}>
      <form onSubmit={handleSubmit} className="space-y-2" noValidate>
        <input
          value={name}
          onChange={(e) => setName(e.target.value)}
          maxLength={MAX_NAME_LENGTH}
          placeholder="부서 이름"
          aria-label="부서 이름"
          className={inputClass}
        />
        <input
          value={description}
          onChange={(e) => setDescription(e.target.value)}
          maxLength={MAX_DESCRIPTION_LENGTH}
          placeholder="설명 (예: 서비스 기획)"
          aria-label="부서 설명"
          className={inputClass}
        />
        {error && <p className="text-small text-red-300">{error}</p>}
        <div className="flex gap-2 pt-2">
          <button
            type="submit"
            disabled={mutation.isPending}
            className="h-9 flex-1 cursor-pointer whitespace-nowrap rounded-md bg-foreground-50 text-body font-medium text-background-950 transition hover:bg-foreground-100 disabled:cursor-default disabled:opacity-60"
          >
            저장
          </button>
          <button
            type="button"
            onClick={onClose}
            className="h-9 flex-1 cursor-pointer whitespace-nowrap rounded-md border border-background-600/80 text-body text-foreground-300 transition hover:bg-background-800/60"
          >
            취소
          </button>
        </div>
      </form>
    </Modal>
  )
}

export default DepartmentManager
