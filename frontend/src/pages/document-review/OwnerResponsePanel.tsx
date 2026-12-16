import { useMutation, useQueryClient } from '@tanstack/react-query'
import { useState } from 'react'

import {
  changeItemsOf,
  documentQueries,
  respondToChange,
  type DocumentReview,
  type TeamResponse,
} from '../../api/documents'
import { respondToNotification } from '../../api/notifications'
import Badge from '../../components/Badge'
import ChangeRequestDialog from '../../components/ChangeRequestDialog'

interface OwnerResponsePanelProps {
  review: DocumentReview
  team: string
  onNotify: (message: string) => void
}

// 영향 팀 팀원의 확인 응답. 어느 버튼이든 읽음 카운트만 올리고 판정 근거로는 쓰지 않는다 (기획서 5-1)
function OwnerResponsePanel({ review, team, onNotify }: OwnerResponsePanelProps) {
  const queryClient = useQueryClient()
  const [requestOpen, setRequestOpen] = useState(false)
  const myTeam = review.teams.find((t) => t.name === team)
  // 실서버에서는 내가 받은 변경 알림에 응답하고, 목업에서는 팀 단위로 응답한다
  const mine = review.changeNotification
  const answered = mine ? mine.response : myTeam?.state === 'done' ? myTeam.response : null

  const respond = useMutation({
    mutationFn: async (response: TeamResponse) => {
      if (mine) await respondToNotification(String(mine.id), response)
      else await respondToChange(review.id, team, response)
    },
    onSuccess: (_, response) => {
      queryClient.invalidateQueries({
        queryKey: mine ? ['documents', 'versions'] : documentQueries.review(review.id).queryKey,
      })
      if (mine) queryClient.invalidateQueries({ queryKey: ['notifications'] })
      onNotify(`'${response}'로 응답했습니다. 제출자 화면의 읽음 카운트에 반영됩니다.`)
    },
  })

  return (
    <section className="panel border-primary-500/25 p-5 md:p-6">
      <div className="flex flex-wrap items-center justify-between gap-2">
        <div>
          <h2 className="text-subtitle font-semibold text-foreground-50">변경 확인</h2>
          <p className="mt-1 text-small text-foreground-500">{team} 팀원으로 응답합니다.</p>
        </div>
        <Badge tone="primary" icon="ri-team-line">
          {team} 읽음 {myTeam?.read ?? 0}/{myTeam?.total ?? 0}
        </Badge>
      </div>

      {answered ? (
        <div className="mt-4 flex flex-wrap items-center gap-2 rounded-md border border-accent-500/30 bg-accent-500/10 px-3.5 py-3 text-body text-accent-200">
          <i className="ri-checkbox-circle-line text-subtitle" />
          {answered}로 응답했습니다
          {!mine && myTeam?.by && <span className="text-foreground-400">· {myTeam.by}</span>}
        </div>
      ) : (
        <div className="mt-4 flex flex-wrap gap-2">
          <button
            type="button"
            onClick={() => respond.mutate('작업 필요')}
            disabled={respond.isPending}
            className="flex h-10 cursor-pointer items-center gap-1.5 whitespace-nowrap rounded-md bg-primary-500 px-5 text-body font-semibold text-background-950 shadow-glow transition hover:bg-primary-400"
          >
            <i className="ri-tools-line text-subtitle" /> 작업 필요
          </button>
          <button
            type="button"
            onClick={() => respond.mutate('작업 불필요')}
            disabled={respond.isPending}
            className="flex h-10 cursor-pointer items-center gap-1.5 whitespace-nowrap rounded-md border border-background-600/80 px-5 text-body text-foreground-200 transition hover:border-background-500 hover:text-foreground-50"
          >
            <i className="ri-check-double-line text-subtitle" /> 작업 불필요
          </button>
        </div>
      )}

      {/* 확인 버튼과 따로 둔다 (세 번째 버튼으로 넣으면 읽음 카운트의 의미가 흐려진다) */}
      <p className="mt-4 border-t border-background-700/60 pt-3 text-small text-foreground-500">
        변경 내용에 문제가 있나요?{' '}
        <button
          type="button"
          onClick={() => setRequestOpen(true)}
          className="cursor-pointer text-primary-300 underline-offset-2 hover:text-primary-200 hover:underline"
        >
          변경 요청
        </button>
      </p>

      {requestOpen && (
        <ChangeRequestDialog
          docId={review.id}
          docName={review.name}
          paragraphs={changeItemsOf(review.view).map((c) => c.label)}
          onClose={() => setRequestOpen(false)}
          onSent={() => {
            setRequestOpen(false)
            onNotify('변경 요청을 보냈습니다. 문서 제출자와 그 팀 PL에게 알림이 갑니다.')
          }}
        />
      )}
    </section>
  )
}

export default OwnerResponsePanel
