import { useMutation, useQueryClient } from '@tanstack/react-query'
import { useState, type FormEvent } from 'react'

import { errorMessage } from '../../api/client'
import { updateProjectTeam, type ProjectTeam } from '../../api/project'
import KeywordInput from '../../components/KeywordInput'
import { withPendingKeyword } from '../../components/keywords'
import { inputClass, submitClass } from './formStyles'

const MAX_TEAM_NAME = 50
const MAX_DESCRIPTION = 300

interface TeamEditFormProps {
  team: ProjectTeam
  onDone: () => void
}

// 팀 이름·설명·키워드 수정 (PM, 그 팀 PL). 키워드는 영향 팀 판정의 주 근거라 작업 중에도 고친다
function TeamEditForm({ team, onDone }: TeamEditFormProps) {
  const queryClient = useQueryClient()
  const [name, setName] = useState(team.name)
  const [description, setDescription] = useState(team.description ?? '')
  const [keywords, setKeywords] = useState(team.keywords)
  const [keywordInput, setKeywordInput] = useState('')
  const [error, setError] = useState('')

  const save = useMutation({
    mutationFn: (allKeywords: string[]) =>
      updateProjectTeam(team.project_id, team.project_team_id, {
        name: name.trim(),
        description: description.trim() || null,
        keywords: allKeywords,
      }),
    onSuccess: () => {
      queryClient.invalidateQueries({ queryKey: ['projects', team.project_id] })
      onDone()
    },
    onError: (err) => setError(errorMessage(err, '팀 정보를 저장하지 못했습니다.')),
  })

  const handleSubmit = (e: FormEvent) => {
    e.preventDefault()
    const allKeywords = withPendingKeyword(keywords, keywordInput)
    if (!name.trim()) {
      setError('팀 이름을 입력해 주세요.')
      return
    }
    if (allKeywords.length === 0) {
      setError('키워드를 하나 이상 입력해 주세요. 영향 팀 판정의 주 근거가 됩니다.')
      return
    }
    setError('')
    save.mutate(allKeywords)
  }

  return (
    <form onSubmit={handleSubmit} className="space-y-3" noValidate>
      <label className="block">
        <span className="mb-1.5 block text-small text-foreground-500">팀 이름</span>
        <input
          value={name}
          onChange={(e) => setName(e.target.value)}
          maxLength={MAX_TEAM_NAME}
          className={inputClass}
        />
      </label>
      <label className="block">
        <span className="mb-1.5 block text-small text-foreground-500">팀 설명</span>
        <textarea
          value={description}
          onChange={(e) => setDescription(e.target.value)}
          maxLength={MAX_DESCRIPTION}
          rows={2}
          placeholder="예: 주문·결제·배송비 계산 API를 담당"
          className="w-full resize-none rounded-md border border-background-600/70 bg-background-800/50 px-3 py-2 text-body leading-relaxed text-foreground-100 outline-none transition placeholder:text-foreground-600 focus:border-primary-500/60"
        />
      </label>
      <div>
        <span className="mb-1.5 block text-small text-foreground-500">
          키워드 <span className="text-foreground-600">(Enter 또는 쉼표로 추가)</span>
        </span>
        <KeywordInput
          keywords={keywords}
          input={keywordInput}
          onKeywordsChange={setKeywords}
          onInputChange={setKeywordInput}
        />
      </div>
      {error && (
        <p role="alert" className="text-small text-red-300">
          {error}
        </p>
      )}
      <div className="flex justify-end gap-2">
        <button
          type="button"
          onClick={onDone}
          className="h-10 cursor-pointer rounded-md border border-background-600/70 px-4 text-body text-foreground-300 transition hover:text-foreground-100"
        >
          취소
        </button>
        <button type="submit" disabled={save.isPending} className={submitClass}>
          {save.isPending ? '저장 중…' : '저장'}
        </button>
      </div>
    </form>
  )
}

export default TeamEditForm
