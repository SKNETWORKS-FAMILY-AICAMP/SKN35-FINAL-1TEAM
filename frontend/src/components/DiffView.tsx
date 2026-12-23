import { memo, Fragment } from 'react'

import type { CellChange, ChangeView, DiffSegment, ParagraphDiff } from '../api/documents'
import { MarkedParts, MarkedPlain } from './ChangeMarks'
import DiffLine, {
  ChangeBadge,
  ChangeHeader,
  type ChangeTone,
  DIFF_CARD,
  SplitLegend,
  SplitRow,
} from './DiffLine'
import { markKind, markPieces, parseMarks } from './markedText'
import { wordDiff } from './wordDiff'

// 변경 보기 (CHG-06): 바뀐 문단과 앞뒤 1문단(문맥)만 그린다. 문서 전체는 원본 다운로드로 본다.
// 문서 업로드 화면(ChangeList)과 같은 줄 단위 diff: 위치 머리줄 + −/+ 줄, 문단 안에서는 바뀐 글자만 강조.
// 개인정보 토큰은 "전화번호 가림" 칩으로 바꿔 보여 준다.

interface DiffViewProps {
  oldLabel: string
  newLabel: string
  view: ChangeView
  firstVersion?: boolean // 비교할 이전 버전이 없는 첫 등록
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
    segments.map((s) => ({
      text: (side === 'old' ? s.old : s.new) ?? '',
      changed: s.op !== 'equal',
    })),
  )
  return <MarkedParts parts={parts} marked={marked} side={side} />
}

const TYPE_LABEL: Record<Exclude<ParagraphDiff['type'], 'unchanged'>, string> = {
  added: '추가',
  removed: '삭제',
  modified: '수정',
  moved: '이동',
}

// 유형 배지 색 (이동은 수정과 구분해 중립색)
const TYPE_TONE: Record<keyof typeof TYPE_LABEL, ChangeTone> = {
  added: 'add',
  removed: 'del',
  modified: 'mod',
  moved: 'neutral',
}

// 바뀐 문단 머리줄: 유형 배지 + 위치, 오른쪽 이전 위치·변경자·순번
function ParagraphHeader({ p, order }: { p: ParagraphDiff; order?: string }) {
  if (p.type === 'unchanged') return null
  const tone = TYPE_TONE[p.type]
  const label =
    (p.type === 'modified' && markKind(p.before ?? '', p.after ?? '')) ||
    `${TYPE_LABEL[p.type]}${p.trivial ? ' (표현 수정)' : ''}`
  return (
    <ChangeHeader
      badges={<ChangeBadge tone={tone}>{label}</ChangeBadge>}
      location={p.location}
      extra={
        <>
          {p.moved_from && <span className="hidden sm:inline">이전 위치 {p.moved_from}</span>}
          {p.author && (
            <span>
              {p.author}
              {p.version ? ` · ${p.version}` : ''}
            </span>
          )}
          {order && <span className="tabular-nums text-foreground-600">{order}</span>}
        </>
      }
    />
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
// 표 행은 한 가지로만 보여 준다 (행 전체 줄 + 칸 줄을 같이 그리면 같은 값이 두 번 나온다):
// 수정은 바뀐 칸 줄만 (행 이름은 머리줄 위치에 있다), 추가·삭제·이동은 행 전체 한 줄
function ChangedParagraph({ p, order }: { p: ParagraphDiff; order?: string }) {
  const cellsOnly = p.type === 'modified' && p.cells.some((c) => c.old !== c.new)
  const showBefore =
    p.before != null && p.type !== 'added' && !(p.type === 'moved' && p.segments.length === 0)
  const showAfter = p.after != null && p.type !== 'removed'
  // 삭제 문단은 구간 강조 없이 통째로 지운 글
  const segments = p.type === 'removed' ? [] : p.segments

  return (
    <section aria-label={`${TYPE_LABEL[p.type as keyof typeof TYPE_LABEL] ?? ''} ${p.location}`}>
      <ParagraphHeader p={p} order={order} />
      {cellsOnly ? (
        <CellLines cells={p.cells} />
      ) : (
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
      )}
    </section>
  )
}

// 묶음 사이 생략 표시: 꽉 찬 줄이 아니라 카드 사이 여백 가운데의 점선 구분
function Gap({ count }: { count: number }) {
  if (count <= 0) return null
  return (
    <div className="flex items-center gap-3 px-1 text-caption text-foreground-600">
      <span className="h-px flex-1 border-t border-dashed border-background-600/70" aria-hidden />
      <span className="flex items-center gap-1">
        <i className="ri-more-line text-small" aria-hidden />
        바뀌지 않은 문단 {count}개
      </span>
      <span className="h-px flex-1 border-t border-dashed border-background-600/70" aria-hidden />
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

// 표지·개정 이력 변경 (문서 정보). 본문 변경과 나눠 맨 위에 접을 수 있게 둔다.
// 업로드 화면 변경 목록(ChangeList)도 같이 쓴다. 바깥에 @container 가 있어야 한다
export function MetaSection({ meta }: { meta: ParagraphDiff[] }) {
  if (meta.length === 0) return null
  return (
    <details
      open
      className="group overflow-hidden rounded-lg border border-background-700/80 bg-background-900/40"
    >
      <summary className="flex cursor-pointer list-none items-center gap-2 px-4 py-2.5 [&::-webkit-details-marker]:hidden">
        <i className="ri-file-info-line text-body text-foreground-400" aria-hidden />
        <span className="text-small font-semibold text-foreground-200">문서 정보</span>
        <span className="text-caption text-foreground-500">
          표지·개정 이력 {meta.length}건 · 변경 요약·영향 판정에는 넣지 않아요
        </span>
        <i
          className="ri-arrow-down-s-line ml-auto text-body text-foreground-500 transition group-open:rotate-180"
          aria-hidden
        />
      </summary>
      <div className="divide-y divide-background-700/40 border-t border-background-700/60">
        {meta.map((p) => (
          <div key={p.id} id={`anchor-${p.id}`} className="scroll-mt-32">
            <ChangedParagraph p={p} />
          </div>
        ))}
      </div>
    </details>
  )
}

function DiffView({ oldLabel, newLabel, view, firstVersion = false }: DiffViewProps) {
  const meta = view.meta ?? []
  // 본문 변경 순번 ('3 / 12'): 긴 문서에서 지금 어디쯤인지
  const changedIds = view.hunks.flatMap((h) =>
    h.paragraphs.filter((p) => p.type !== 'unchanged').map((p) => p.id),
  )
  const orderOf = new Map(changedIds.map((id, i) => [id, `${i + 1} / ${changedIds.length}`]))

  return (
    <div className="@container">
      <Legend oldLabel={oldLabel} newLabel={newLabel} />
      <div className="space-y-3 p-4">
        <MetaSection meta={meta} />
        {view.hunks.length === 0 ? (
          <p className="px-1 py-8 text-center text-body text-foreground-500">
            {firstVersion
              ? '첫 등록이라 비교할 이전 버전이 없습니다. 내용은 원본 다운로드로 확인해 주세요.'
              : meta.length > 0
                ? '본문은 바뀌지 않았습니다. 문서 정보(표지·개정 이력)만 바뀌었어요.'
                : '바뀐 문단이 없습니다. 서식·이미지만 바뀌었을 수 있으니 원본을 확인해 주세요.'}
          </p>
        ) : (
          <>
            {view.hunks.map((hunk) => (
              <Fragment key={hunk.paragraphs[0].id}>
                <Gap count={hunk.skipped} />
                <div className={DIFF_CARD}>
                  {hunk.paragraphs.map((p) =>
                    p.type === 'unchanged' ? (
                      // 앞뒤 문맥 문단: 기호 없이 흐리게
                      <div key={p.id} id={`anchor-${p.id}`} className="scroll-mt-32">
                        <DiffLine tone="context">
                          <MarkedPlain marked={parseMarks(p.after ?? '')} />
                        </DiffLine>
                      </div>
                    ) : (
                      <div key={p.id} id={`anchor-${p.id}`} className="scroll-mt-32">
                        <ChangedParagraph p={p} order={orderOf.get(p.id)} />
                      </div>
                    ),
                  )}
                </div>
              </Fragment>
            ))}
            <Gap count={view.skipped_after} />
          </>
        )}
      </div>
    </div>
  )
}

export default memo(DiffView)
