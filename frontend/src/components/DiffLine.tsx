import type { ReactNode } from 'react'

import { MaskedText } from './AnalysisNotices'
import type { Part } from './wordDiff'

// 줄 단위 diff 한 줄. 문서 업로드 변경 목록(ChangeList)과 승인 화면 변경 보기(DiffView)가 같이 쓴다.
// 상자 없이 줄 전체 옅은 바탕 + 왼쪽 −/+ 기호로 구분한다

export type LineTone = 'add' | 'del' | 'context'

const LINE_STYLE: Record<LineTone, { row: string; sign: string; text: string; mark: string }> = {
  add: { row: 'diff-line-add', sign: 'diff-sign-add', text: 'text-foreground-50', mark: '+' },
  del: { row: 'diff-line-del', sign: 'diff-sign-del', text: 'text-foreground-300', mark: '−' },
  context: { row: '', sign: 'text-foreground-600', text: 'text-foreground-500', mark: '' },
}

const SR_LABEL: Record<LineTone, string> = {
  add: '추가된 글: ',
  del: '삭제된 글: ',
  context: '그대로: ',
}

function DiffLine({
  tone,
  field,
  title,
  className = '',
  children,
}: {
  tone: LineTone
  field?: string
  title?: string
  className?: string
  children: ReactNode
}) {
  const style = LINE_STYLE[tone]
  return (
    <div
      className={`grid h-full grid-cols-[36px_minmax(0,1fr)] ${style.row} ${className}`}
      title={title}
    >
      <span
        aria-hidden
        className={`select-none pt-2 text-center text-body font-medium tabular-nums ${style.sign}`}
      >
        {style.mark}
      </span>
      <p className={`break-words py-2 pr-5 text-body leading-[1.7] ${style.text}`}>
        <span className="sr-only">{SR_LABEL[tone]}</span>
        {field && (
          <span className="mr-2 inline-flex rounded-sm bg-background-700/70 px-1.5 align-[1px] text-caption text-foreground-400">
            {field}
          </span>
        )}
        {children}
      </p>
    </div>
  )
}

// 나란히 보기 한 줄: 왼쪽 이전, 오른쪽 이후. 한쪽만 있으면 빈 칸을 남겨 열 위치를 지킨다.
// 바깥에 @container 가 있어야 하고, 그 폭이 36rem(576px) 보다 좁으면 위아래로 쌓는다
export function SplitRow({ before, after }: { before?: ReactNode; after?: ReactNode }) {
  return (
    <div className="grid grid-cols-1 @xl:grid-cols-2">
      <div className={`min-w-0 ${before ? '' : 'hidden bg-background-900/40 @xl:block'}`}>
        {before}
      </div>
      <div
        className={`min-w-0 @xl:border-l @xl:border-background-700/60 ${after ? '' : 'hidden bg-background-900/40 @xl:block'}`}
      >
        {after}
      </div>
    </div>
  )
}

// 나란히 보기 열 이름. 좁은 자리에서는 한 줄로 이어 붙인다
export function SplitLegend({
  oldLabel,
  newLabel,
  hint,
  className = '',
}: {
  oldLabel: ReactNode
  newLabel: ReactNode
  hint?: ReactNode
  className?: string
}) {
  return (
    <div
      className={`flex flex-wrap items-center gap-x-4 gap-y-1 border-b border-background-700/60 text-small @xl:grid @xl:grid-cols-2 ${className}`}
    >
      <span className="flex items-center gap-1.5 py-2.5 pl-5 text-foreground-400">
        <span className="diff-sign-del font-semibold" aria-hidden>
          −
        </span>
        {oldLabel}
      </span>
      <span className="flex items-center gap-1.5 py-2.5 pl-5 pr-5 text-foreground-200 @xl:border-l @xl:border-background-700/60">
        <span className="diff-sign-add font-semibold" aria-hidden>
          +
        </span>
        {newLabel}
        {hint && <span className="ml-auto text-caption text-foreground-600">{hint}</span>}
      </span>
    </div>
  )
}

// 변경 유형 배지 색. 승인 화면 변경 보기(DiffView)와 업로드 화면 변경 목록(ChangeList)이 같이 쓴다
export type ChangeTone = 'add' | 'del' | 'mod' | 'neutral'

const BADGE_STYLE: Record<ChangeTone, string> = {
  add: 'bg-[var(--diff-added-bg)] text-[var(--diff-added)]',
  del: 'bg-[var(--diff-removed-bg)] text-[var(--diff-removed)]',
  mod: 'bg-[var(--diff-modified-bg)] text-[var(--diff-modified-text)]',
  neutral: 'bg-background-700/70 text-foreground-300',
}

// 변경 묶음 카드 틀: 테두리 + 둥근 모서리, 안쪽 줄은 옅은 선으로만. 카드 사이는 바깥에서 여백(space-y-3)으로 띄운다
export const DIFF_CARD =
  'overflow-hidden rounded-lg border border-background-700/80 divide-y divide-background-700/40'

export function ChangeBadge({ tone, children }: { tone: ChangeTone; children: ReactNode }) {
  return (
    <span
      className={`shrink-0 rounded-sm px-1.5 py-px text-caption font-semibold ${BADGE_STYLE[tone]}`}
    >
      {children}
    </span>
  )
}

// 변경 머리줄 (코드 diff 의 @@ 줄): 유형 배지 + 위치, 오른쪽 보조 정보(변경자·순번 등)
export function ChangeHeader({
  badges,
  location,
  extra,
}: {
  badges: ReactNode
  location: string
  extra?: ReactNode
}) {
  return (
    <div className="flex items-center gap-2.5 bg-background-800/60 px-4 py-2">
      <span className="flex shrink-0 items-center gap-1">{badges}</span>
      <span className="min-w-0 truncate text-small font-medium text-foreground-200">
        {location || '위치 정보 없음'}
      </span>
      {extra && (
        <span className="ml-auto flex shrink-0 items-center gap-2 text-caption text-foreground-500">
          {extra}
        </span>
      )}
    </div>
  )
}

// wordDiff 결과를 그린다. 바뀐 어절만 빨강(이전)·초록(이후)으로
export function Marked({ parts, side }: { parts: Part[]; side: 'old' | 'new' }) {
  return (
    <>
      {parts.map((p, i) =>
        p.changed && p.text.trim() ? (
          <span key={i} className={side === 'old' ? 'diff-mark-del' : 'diff-mark-ins'}>
            <MaskedText text={p.text} />
          </span>
        ) : (
          <MaskedText key={i} text={p.text} />
        ),
      )}
    </>
  )
}

export default DiffLine
