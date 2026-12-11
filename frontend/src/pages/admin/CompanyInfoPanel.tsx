import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query'
import { useState, type FormEvent } from 'react'

import { errorMessage } from '../../api/client'
import { companyQueries, updateCompany } from '../../api/organizations'

// backend/app/organizations/schemas.py 의 CompanyUpdateRequest
const MAX_NAME_LENGTH = 50

const inputClass =
  'h-10 w-full rounded-md border border-background-600/70 bg-background-800/50 px-3 text-body text-foreground-100 outline-none transition focus:border-primary-500/60'

interface CompanyInfoPanelProps {
  onNotify: (message: string) => void
}

// 회사 이름만 바꿀 수 있다. 메일 도메인은 직원 가입 기준이라 고정
function CompanyInfoPanel({ onNotify }: CompanyInfoPanelProps) {
  const queryClient = useQueryClient()
  const { data: company } = useQuery(companyQueries.mine())
  // 입력 전에는 서버 값을 보여 준다
  const [draft, setDraft] = useState<string | null>(null)
  const [error, setError] = useState('')
  const name = draft ?? company?.name ?? ''

  const mutation = useMutation({
    mutationFn: () => updateCompany(name.trim()),
    onSuccess: (updated) => {
      queryClient.setQueryData(companyQueries.mine().queryKey, updated)
      setDraft(null)
      onNotify('회사 이름을 바꿨습니다.')
    },
    onError: (err) =>
      setError(errorMessage(err, '회사 정보를 바꾸지 못했습니다. 잠시 후 다시 시도해 주세요.')),
  })

  const handleSubmit = (e: FormEvent) => {
    e.preventDefault()
    if (!name.trim()) {
      setError('회사 이름을 입력해 주세요.')
      return
    }
    setError('')
    mutation.mutate()
  }

  if (!company) return null

  const unchanged = name.trim() === (company.name ?? '')

  return (
    <form onSubmit={handleSubmit} className="panel space-y-4 p-6" noValidate>
      <div className="grid grid-cols-1 gap-2 sm:grid-cols-[120px_1fr_auto] sm:items-center">
        <label htmlFor="company-name" className="text-small text-foreground-400">
          회사 이름
        </label>
        <input
          id="company-name"
          value={name}
          onChange={(e) => setDraft(e.target.value)}
          maxLength={MAX_NAME_LENGTH}
          className={inputClass}
        />
        <button
          type="submit"
          disabled={mutation.isPending || unchanged}
          className="h-10 cursor-pointer whitespace-nowrap rounded-md border border-background-600/80 px-4 text-body text-foreground-100 transition hover:bg-background-800/60 disabled:cursor-default disabled:opacity-40"
        >
          저장
        </button>
      </div>
      <div className="grid grid-cols-1 gap-2 sm:grid-cols-[120px_1fr]">
        <span className="text-small text-foreground-400">메일 도메인</span>
        <span className="text-body text-foreground-200">
          {company.email_domain}
          <span className="ml-2 text-small text-foreground-600">변경 불가</span>
        </span>
      </div>
      {error && <p className="text-small text-red-300">{error}</p>}
    </form>
  )
}

export default CompanyInfoPanel
