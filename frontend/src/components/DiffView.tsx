import { Fragment } from 'react'

import type { CellChange, ChangeView, DiffSegment, ParagraphDiff } from '../api/documents'
import { MarkedParts, MarkedPlain } from './ChangeMarks'
import DiffLine, { DiffHeader, SplitLegend, SplitRow } from './DiffLine'
import { markKind, markPieces, parseMarks } from './markedText'
import { wordDiff } from './wordDiff'

// 변경 보기 (CHG-06): 바뀐 문단과 앞뒤 1문단(문맥)만 그린다. 문서 전체는 원본 다운로드로 본다.
// 문서 업로드 화면(ChangeList)과 같은 줄 단위 diff: 위치 머리줄 + −/+ 줄, 문단 안에서는 바뀐 글자만 강조.
// 개인정보 토큰은 "전화번호 가림" 칩으로 바꿔 보여 준다.

interface DiffViewProps {
  oldLabel: string
  newLabel: string
  view: ChangeView
}

// side 쪽 글만 그리고, 바뀐 구간은 강조한다. 구간 정보가 없으면(추가·삭제·단순 이동) 글 전체를 그대로.
// 취소선·빨간 글씨 기호(~~, <red>)는 떼고 실제 서식으로 그린다
function SegmentText({
  segments,
  side,
  text,
}: {
  segments: DiffSegment[]
  side: 'old' | 'new'
  text: string
}) {
  if (segments.length === 0) return <MarkedPlain marked={parseMarks(text)} />
  const { marked, parts } = markPieces(
    segments.map((s) => ({ text: (side === 'old' ? s.old : s.new) ?? '', changed: s.op !== 'equal' })),
  )
  return <MarkedParts parts={parts} marked={marked} side={side} />
}

const TYPE_LABEL: Record<Exclude<ParagraphDiff['type'], 'unchanged'>, string> = {
  added: '추가',
  removed: '삭제',
  modified: '수정',
  moved: '이동',
}

function HeaderExtra({ p }: { p: ParagraphDiff }) {
  if (p.type === 'unchanged') return null
  return (
    <>
      {p.moved_from && <span className="hidden sm:inline">이전 위치 {p.moved_from}</span>}
      {p.author && (
        <span>
          {p.author}
          {p.version ? ` · ${p.version}` : ''}
        </span>
      )}
      <span className="font-medium text-foreground-300">
        {(p.type === 'modified' && markKind(p.before ?? '', p.after ?? '')) || (
          <>
            {TYPE_LABEL[p.type]}
            {p.trivial && ' (표현 수정)'}
          </>
        )}
      </span>
    </>
  )
}

// 표 행이면 바뀐 칸만 칸 이름을 붙여 한 줄씩
function CellLines({ cells }: { cells: CellChange[] }) {
  const changed = cells.filter((c) => c.old !== c.new)
  return (
    <>
      {changed.map((c) => {
        // 묶음 행이면 같은 열이 행마다 오므로 행 이름을 붙인다 ('3.10 · 일정 > 종료')
        const field = c.row ? `${c.row} · ${c.column}` : c.column
        const old = parseMarks(c.old)
        const next = parseMarks(c.new)
        const diff = c.old && c.new ? wordDiff(old.plain, next.plain) : null
        return (
          <SplitRow
            key={field}
            before={
              c.old && (
                <DiffLine tone="del" field={field}>
                  {diff ? (
                    <MarkedParts parts={diff[0]} marked={old} side="old" />
                  ) : (
                    <MarkedPlain marked={old} />
                  )}
                </DiffLine>
              )
            }
            after={
              c.new && (
                <DiffLine tone="add" field={field}>
                  {diff ? (
                    <MarkedParts parts={diff[1]} marked={next} side="new" />
                  ) : (
                    <MarkedPlain marked={next} />
                  )}
                </DiffLine>
              )
            }
          />
        )
      })}
    </>
  )
}

// 바뀐 문단 하나. 이동만 하고 글이 같으면 이후 쪽만 보여 준다
function ChangedParagraph({ p }: { p: ParagraphDiff }) {
  const showBefore =
    p.before != null && p.type !== 'added' && !(p.type === 'moved' && p.segments.length === 0)
  const showAfter = p.after != null && p.type !== 'removed'
  // 삭제 문단은 구간 강조 없이 통째로 지운 글
  const segments = p.type === 'removed' ? [] : p.segments

  return (
    <section aria-label={`${TYPE_LABEL[p.type as keyof typeof TYPE_LABEL] ?? ''} ${p.location}`}>
      <DiffHeader location={p.location} extra={<HeaderExtra p={p} />} />
      <div className="border-b border-background-700/60">
        <SplitRow
          before={
            showBefore && (
              <DiffLine tone="del">
                <SegmentText segments={segments} side="old" text={p.before ?? ''} />
              </DiffLine>
            )
          }
          after={
            showAfter && (
              <DiffLine tone="add">
                <SegmentText segments={segments} side="new" text={p.after ?? ''} />
              </DiffLine>
            )
          }
        />
        <CellLines cells={p.cells} />
      </div>
    </section>
  )
}

function Gap({ count }: { count: number }) {
  if (count <= 0) return null
  return (
    <div className="flex items-center justify-center gap-1.5 border-b border-background-700/60 bg-background-900/40 py-1.5 text-caption text-foreground-600">
      <i className="ri-more-line text-small" aria-hidden />
      바뀌지 않은 문단 {count}개
    </div>
  )
}

function Legend({ oldLabel, newLabel }: Pick<DiffViewProps, 'oldLabel' | 'newLabel'>) {
  return (
    <SplitLegend
      oldLabel={oldLabel}
      newLabel={newLabel}
      hint="바뀐 글자만 색으로 표시"
      className="sticky top-[68px] z-10 bg-background-950/90 backdrop-blur-md"
    />
  )
}

function DiffView({ oldLabel, newLabel, view }: DiffViewProps) {
  if (view.hunks.length === 0) {
    return (
      <div className="@container">
        <Legend oldLabel={oldLabel} newLabel={newLabel} />
        <p className="px-5 py-10 text-center text-body text-foreground-500">
          바뀐 문단이 없습니다. 서식·이미지만 바뀌었을 수 있으니 원본을 확인해 주세요.
        </p>
      </div>
    )
  }

  return (
    <div className="@container">
      <Legend oldLabel={oldLabel} newLabel={newLabel} />
      {view.hunks.map((hunk) => (
        <Fragment key={hunk.paragraphs[0].id}>
          <Gap count={hunk.skipped} />
          {hunk.paragraphs.map((p) =>
            p.type === 'unchanged' ? (
              // 앞뒤 문맥 문단: 기호 없이 흐리게
              <div
                key={p.id}
                id={`anchor-${p.id}`}
                className="scroll-mt-32 border-b border-background-700/60"
              >
                <DiffLine tone="context">
                  <MarkedPlain marked={parseMarks(p.after ?? '')} />
                </DiffLine>
              </div>
            ) : (
              <div key={p.id} id={`anchor-${p.id}`} className="scroll-mt-32">
                <ChangedParagraph p={p} />
              </div>
            ),
          )}
        </Fragment>
      ))}
      <Gap count={view.skipped_after} />
    </div>
  )
}

export default DiffView
