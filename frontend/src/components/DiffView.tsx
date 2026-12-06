import { Fragment } from 'react'

import type { CellChange, ChangeView, DiffSegment, ParagraphDiff } from '../api/documents'
import { MaskedText } from './AnalysisNotices'

// 변경 보기 (CHG-06): 바뀐 문단과 앞뒤 1문단(문맥)만 그린다. 문서 전체는 원본 다운로드로 본다.
// 문단 안에서는 바뀐 글자만 강조하고, 개인정보 토큰은 "전화번호 가림" 칩으로 바꿔 보여 준다.

export type DiffMode = 'split' | 'unified'

interface DiffViewProps {
  mode: DiffMode
  oldLabel: string
  newLabel: string
  view: ChangeView
}

function AuthorTag({ author, version }: { author: string; version?: string | null }) {
  return (
    <span className="mt-2 inline-flex items-center gap-1 rounded-full border border-background-600/70 bg-background-900/70 px-2 py-0.5 text-caption text-foreground-400">
      <span className="flex h-5 w-5 items-center justify-center rounded-full bg-secondary-700/70 text-caption text-secondary-100">
        {author.slice(0, 1)}
      </span>
      {author}
      {version ? ` · ${version}` : ''}
    </span>
  )
}

// side 쪽 글만 그리고, 바뀐 구간은 강조한다. 구간 정보가 없으면(추가·삭제·단순 이동) 글 전체를 그대로
function SegmentText({
  segments,
  side,
  text,
}: {
  segments: DiffSegment[]
  side: 'old' | 'new'
  text: string
}) {
  if (segments.length === 0) return <MaskedText text={text} />
  return (
    <>
      {segments.map((s, i) => {
        const part = side === 'old' ? s.old : s.new
        if (!part) return null
        if (s.op === 'equal') return <MaskedText key={i} text={part} />
        return (
          <span key={i} className={side === 'old' ? 'diff-mark-del' : 'diff-mark-ins'}>
            <MaskedText text={part} />
          </span>
        )
      })}
    </>
  )
}

// 표 행이면 바뀐 칸만 따로 한 줄씩
function CellList({ cells }: { cells: CellChange[] }) {
  const changed = cells.filter((c) => c.old !== c.new)
  if (changed.length === 0) return null
  return (
    <ul className="mt-2 space-y-0.5 border-t border-background-700/50 pt-2">
      {changed.map((c) => (
        <li key={c.column} className="text-small leading-relaxed text-foreground-400">
          <span className="text-foreground-500">{c.column}</span>{' '}
          {c.old && (
            <span className="diff-mark-del">
              <MaskedText text={c.old} />
            </span>
          )}
          {c.old && c.new && ' → '}
          {c.new && (
            <span className="diff-mark-ins">
              <MaskedText text={c.new} />
            </span>
          )}
        </li>
      ))}
    </ul>
  )
}

const TYPE_LABEL: Record<Exclude<ParagraphDiff['type'], 'unchanged'>, string> = {
  added: '추가',
  removed: '삭제',
  modified: '수정',
  moved: '이동',
}

function ParagraphHeader({ p }: { p: ParagraphDiff }) {
  if (p.type === 'unchanged') return null
  return (
    <p className="mb-1.5 flex flex-wrap items-center gap-x-2 gap-y-0.5 text-caption text-foreground-500">
      <span className="font-medium text-foreground-300">
        {TYPE_LABEL[p.type]}
        {p.trivial && ' (표현 수정)'}
      </span>
      <span>{p.location}</span>
      {p.moved_from && <span>· 이전 위치 {p.moved_from}</span>}
    </p>
  )
}

function rowClass(p: ParagraphDiff) {
  if (p.type === 'added') return 'diff-row diff-added'
  if (p.type === 'removed') return 'diff-row diff-removed'
  return 'diff-row diff-modified'
}

// 바뀐 문단 하나. 이동만 하고 글이 같으면 이후 쪽만 보여 준다
function ChangedParagraph({ p, mode }: { p: ParagraphDiff; mode: DiffMode }) {
  const showBefore = p.before != null && p.type !== 'added' && !(p.type === 'moved' && p.segments.length === 0)
  const showAfter = p.after != null && p.type !== 'removed'
  const before = showBefore && (
    <p className="text-subtitle leading-[1.75] text-foreground-300">
      <SegmentText segments={p.segments} side="old" text={p.before ?? ''} />
    </p>
  )
  const after = showAfter && (
    <>
      <p className="text-subtitle leading-[1.75] text-foreground-50">
        <SegmentText segments={p.segments} side="new" text={p.after ?? ''} />
      </p>
      <CellList cells={p.cells} />
      {p.author && <AuthorTag author={p.author} version={p.version} />}
    </>
  )

  if (p.type === 'removed') {
    return (
      <div className="diff-row diff-removed">
        <ParagraphHeader p={p} />
        <p className="diff-text text-subtitle leading-[1.75]">
          <MaskedText text={p.before ?? ''} />
        </p>
        <CellList cells={p.cells} />
        {p.author && <AuthorTag author={p.author} version={p.version} />}
      </div>
    )
  }

  if (mode === 'unified' || !showBefore) {
    return (
      <div className={rowClass(p)}>
        <ParagraphHeader p={p} />
        {before && <div className="mb-2 border-b border-background-700/50 pb-2">{before}</div>}
        {after}
      </div>
    )
  }

  return (
    <div className={rowClass(p)}>
      <ParagraphHeader p={p} />
      <div className="grid grid-cols-1 gap-3 lg:grid-cols-2">
        <div className="min-w-0">{before}</div>
        <div className="min-w-0 border-t border-background-700/50 pt-2 lg:border-l lg:border-t-0 lg:pl-3 lg:pt-0">
          {after}
        </div>
      </div>
    </div>
  )
}

function Gap({ count }: { count: number }) {
  if (count <= 0) return null
  return (
    <div className="flex items-center gap-3 py-1 text-caption text-foreground-600">
      <span className="h-px flex-1 bg-background-700/70" />
      바뀌지 않은 문단 {count}개
      <span className="h-px flex-1 bg-background-700/70" />
    </div>
  )
}

function Legend({ oldLabel, newLabel }: Pick<DiffViewProps, 'oldLabel' | 'newLabel'>) {
  return (
    <div className="sticky top-[68px] z-10 mb-3 flex flex-wrap items-center gap-2 rounded-md border border-background-700/70 bg-background-950/90 px-3 py-2 backdrop-blur-md">
      <span className="flex items-center gap-1.5 text-caption text-foreground-500">
        <span className="h-1.5 w-1.5 rounded-full bg-foreground-500" />
        {oldLabel}
      </span>
      <i className="ri-arrow-right-line text-caption text-foreground-600" />
      <span className="flex items-center gap-1.5 text-caption text-primary-300">
        <span className="h-1.5 w-1.5 rounded-full bg-primary-400" />
        {newLabel}
      </span>
      <span className="ml-auto flex flex-wrap items-center gap-2.5 text-caption text-foreground-500">
        <span className="flex items-center gap-1">
          <span className="h-2 w-2 rounded-sm bg-accent-500/70" /> 추가
        </span>
        <span className="flex items-center gap-1">
          <span className="h-2 w-2 rounded-sm bg-red-400/70" /> 삭제
        </span>
        <span className="flex items-center gap-1">
          <span className="h-2 w-2 rounded-sm bg-amber-400/70" /> 수정
        </span>
      </span>
    </div>
  )
}

function DiffView({ mode, oldLabel, newLabel, view }: DiffViewProps) {
  if (view.hunks.length === 0) {
    return (
      <div>
        <Legend oldLabel={oldLabel} newLabel={newLabel} />
        <p className="px-3 py-8 text-center text-body text-foreground-500">
          바뀐 문단이 없습니다. 서식·이미지만 바뀌었을 수 있으니 원본을 확인해 주세요.
        </p>
      </div>
    )
  }

  return (
    <div>
      <Legend oldLabel={oldLabel} newLabel={newLabel} />
      <div className="space-y-2.5">
        {view.hunks.map((hunk) => (
          <Fragment key={hunk.paragraphs[0].id}>
            <Gap count={hunk.skipped} />
            <div className="space-y-2">
              {hunk.paragraphs.map((p) =>
                p.type === 'unchanged' ? (
                  // 앞뒤 문맥 문단: 흐리게
                  <div
                    key={p.id}
                    id={`anchor-${p.id}`}
                    className="scroll-mt-32 rounded-md px-3.5 py-2 text-body leading-[1.75] text-foreground-500 md:px-4"
                  >
                    <MaskedText text={p.after ?? ''} />
                  </div>
                ) : (
                  <div key={p.id} id={`anchor-${p.id}`} className="scroll-mt-32">
                    <ChangedParagraph p={p} mode={mode} />
                  </div>
                ),
              )}
            </div>
          </Fragment>
        ))}
        <Gap count={view.skipped_after} />
      </div>
    </div>
  )
}

export default DiffView
