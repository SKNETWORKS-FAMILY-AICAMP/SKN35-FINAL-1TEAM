import { useMutation, useQueryClient } from '@tanstack/react-query'
import { useState } from 'react'

import { errorMessage } from '../../api/client'
import { documentQueries, updateImpactTeams, type DocumentReview } from '../../api/documents'
import { useCurrentUser } from '../../hooks/useAuth'

interface ImpactTeamEditorProps {
  review: DocumentReview
  onNotify: (message: string) => void
}

// 승인권자도 영향 팀을 추가·제외한다. 바꾼 기록은 추론 로그에 남아 다음 판정의 예시로 쓰인다
function ImpactTeamEditor({ review, onNotify }: ImpactTeamEditorProps) {
  const queryClient = useQueryClient()
  const { teams: projectTeams } = useCurrentUser()
  const current = review.teams.map((t) => t.name)
  const [selected, setSelected] = useState<string[]>(current)
  const [reason, setReason] = useState('')
  const [error, setError] = useState('')

  const allTeams = [
    ...current,
    ...projectTeams.flatMap((t) => (t.name && !current.includes(t.name) ? [t.name] : [])),
  ]
  const changed =
    selected.length !== current.length || selected.some((name) => !current.includes(name))

  const save = useMutation({
    mutationFn: () => updateImpactTeams(review.id, selected, reason.trim()),
    onSuccess: () => {
      queryClient.invalidateQueries({ queryKey: documentQueries.review(review.id).queryKey })
      setReason('')
      onNotify('영향 팀을 수정했습니다. 승인하면 바뀐 팀에 알림이 갑니다.')
    },
    onError: (err) => setError(errorMessage(err, '영향 팀을 저장하지 못했습니다.')),
  })

  const toggle = (name: string) =>
    setSelected((prev) => (prev.includes(name) ? prev.filter((n) => n !== name) : [...prev, name]))

  return (
    <div className="mt-5 rounded-md border border-background-700/70 bg-background-900/40 p-4">
      <div className="flex flex-wrap items-center justify-between gap-2">
        <p className="text-subtitle text-foreground-100">영향 팀 확인</p>
        <span className="text-caption text-foreground-500">알림 대상 {selected.length}팀</span>
      </div>
      <p className="mt-1 text-small text-foreground-500">
        AI 판정과 제출자 확인을 거친 팀입니다. 빠진 팀은 추가하고 관련 없는 팀은 제외하세요.
      </p>

      <ul className="mt-3 flex flex-wrap gap-1.5">
        {allTeams.map((name) => {
          const on = selected.includes(name)
          const suggested = review.teams.find((t) => t.name === name)
          return (
            <li key={name}>
              <button
                type="button"
                onClick={() => toggle(name)}
                aria-pressed={on}
                title={suggested?.reason}
                className={`flex h-8 cursor-pointer items-center gap-1.5 rounded-full border px-3 text-small transition ${on ? 'border-primary-500/40 bg-primary-500/10 text-primary-200' : 'border-background-600/70 text-foreground-400 hover:text-foreground-100'}`}
              >
                <i className={on ? 'ri-check-line' : 'ri-add-line'} />
                {name}
              </button>
            </li>
          )
        })}
      </ul>

      {changed && (
        <div className="mt-3 flex flex-wrap items-center gap-2">
          <input
            value={reason}
            onChange={(e) => setReason(e.target.value)}
            placeholder="바꾼 이유 (선택 · 판정 개선에 사용)"
            className="h-9 min-w-[200px] flex-1 rounded-md border border-background-600/70 bg-background-800/50 px-3 text-small text-foreground-100 outline-none focus:border-primary-500/60"
          />
          <button
            type="button"
            onClick={() => save.mutate()}
            disabled={save.isPending}
            className="h-9 cursor-pointer whitespace-nowrap rounded-md bg-foreground-50 px-4 text-small font-medium text-background-950 transition hover:bg-foreground-100 disabled:cursor-default disabled:opacity-60"
          >
            영향 팀 저장
          </button>
          <button
            type="button"
            onClick={() => setSelected(current)}
            className="h-9 cursor-pointer whitespace-nowrap rounded-md px-3 text-small text-foreground-400 transition hover:text-foreground-100"
          >
            되돌리기
          </button>
        </div>
      )}
      {error && <p className="mt-2 text-small text-red-300">{error}</p>}
    </div>
  )
}

export default ImpactTeamEditor
