import { memo, useState } from 'react'

import type { ChangeRow, ParagraphDiff } from '../api/documents'
import { MarkedParts, MarkedPlain } from './ChangeMarks'
import { MetaSection } from './DiffView'
import { parseMarks } from './markedText'
import Line, {
  ChangeBadge,
  ChangeHeader,
  type ChangeTone,
  DIFF_CARD,
  SplitLegend,
  SplitRow,
} from './DiffLine'
import { wordDiff } from './wordDiff'

// 문서 업로드 화면의 변경 목록. 코드 리뷰 diff 처럼 위치별 머리줄 + 왼쪽 이전 / 오른쪽 이후로 나란히 보여 준다.
// 줄마다 상자를 씌우지 않고, 바뀐 낱말만 강조해 무엇이 달라졌는지 바로 읽히게 한다.

// 글은 그대로 두고 취소선·빨간 글씨만 그은 변경. 이전·이후를 나란히 보여 주는 '수정'으로 센다
const MARKED_KINDS = ['삭제 표시', '변경 표시']

// "수정 (표현 수정)" 처럼 뒤에 붙는 말을 떼고 앞 낱말만 본다
const changeKind = (row: ChangeRow) =>
  MARKED_KINDS.some((kind) => row.유형.startsWith(kind)) ? '수정' : row.유형.split(' ')[0]

const squash = (text: string) => text.normalize('NFC').replace(/\s+/g, ' ').trim()

// 표의 행 이름(첫 열)이 바뀌면 그 행의 칸을 모두 내려 준다. 그중 값이 그대로인 칸은 바뀐 줄로 세지 않는다
const isSameValue = (row: ChangeRow) =>
  Boolean(row.항목) &&
  (changeKind(row) === '수정' || changeKind(row) === '이동') &&
  squash(row['이전 값']) === squash(row['이후 값'])

function ChangeLines({ row }: { row: ChangeRow }) {
  const kind = changeKind(row)
  const before = row['이전 값']
  const after = row['이후 값']
  const field = row.항목 || undefined
  // 취소선·빨간 글씨 기호를 떼고 서식으로 그린다. 낱말 비교도 기호를 뗀 글로 해서 기호 때문에 강조되지 않게 한다
  const old = parseMarks(before)
  const next = parseMarks(after)

  if (isSameValue(row)) {
    return (
      <Line tone="context" field={field} title="행 이름이 바뀌어 같은 행의 칸을 함께 보여 줍니다">
        <MarkedPlain marked={next} />
      </Line>
    )
  }
  if (kind === '추가') {
    return (
      <SplitRow
        after={
          <Line tone="add" field={field}>
            <MarkedPlain marked={next} />
          </Line>
        }
      />
    )
  }
  if (kind === '삭제') {
    return (
      <SplitRow
        before={
          <Line tone="del" field={field}>
            <MarkedPlain marked={old} />
          </Line>
        }
      />
    )
  }
  const diff = before && after ? wordDiff(old.plain, next.plain) : null
  return (
    <SplitRow
      before={
        before && (
          <Line tone="del" field={field}>
            {diff ? (
              <MarkedParts parts={diff[0]} marked={old} side="old" />
            ) : (
              <MarkedPlain marked={old} />
            )}
          </Line>
        )
      }
      after={
        after && (
          <Line tone="add" field={field}>
            {diff ? (
              <MarkedParts parts={diff[1]} marked={next} side="new" />
            ) : (
              <MarkedPlain marked={next} />
            )}
          </Line>
        )
      }
    />
  )
}

interface Group {
  location: string
  rows: ChangeRow[]
}

// 같은 위치가 이어지면 한 묶음(머리줄 하나)으로
function groupByLocation(rows: ChangeRow[]): Group[] {
  const groups: Group[] = []
  for (const row of rows) {
    const last = groups[groups.length - 1]
    if (last && last.location === row.위치) last.rows.push(row)
    else groups.push({ location: row.위치, rows: [row] })
  }
  return groups
}

const KIND_TONE: Record<string, ChangeTone> = { 추가: 'add', 삭제: 'del', 수정: 'mod' }

// 묶음 안 유형별 건수 ('삭제 2', '수정'). 값이 그대로인 칸은 세지 않는다
function groupLabels(rows: ChangeRow[]) {
  const counts = new Map<string, { n: number; tone: ChangeTone }>()
  for (const row of rows) {
    if (isSameValue(row)) continue
    const label = row.유형
    const tone = KIND_TONE[changeKind(row)] ?? 'neutral' // 이동은 중립색
    counts.set(label, { n: (counts.get(label)?.n ?? 0) + 1, tone })
  }
  return [...counts].map(([label, { n, tone }]) => ({
    text: n > 1 ? `${label} ${n}` : label,
    tone,
  }))
}

// 묶음 머리줄: 유형별 배지 + 위치
function GroupHeader({ group }: { group: Group }) {
  const labels = groupLabels(group.rows)
  return (
    <ChangeHeader
      location={group.location}
      badges={labels.map((l) => (
        <ChangeBadge key={l.text} tone={l.tone}>
          {l.text}
        </ChangeBadge>
      ))}
    />
  )
}

const INITIAL_GROUPS = 12

export function ChangeStats({ rows }: { rows: ChangeRow[] }) {
  const count = (kind: string) =>
    rows.filter((r) => changeKind(r) === kind && !isSameValue(r)).length
  const stats = [
    { label: '추가', value: count('추가'), className: 'diff-sign-add' },
    { label: '삭제', value: count('삭제'), className: 'diff-sign-del' },
    { label: '수정', value: count('수정') + count('이동'), className: 'diff-sign-mod' },
  ]
  return (
    <dl className="flex items-center gap-3 text-small">
      {stats.map((s) => (
        <div key={s.label} className="flex items-baseline gap-1">
          <dt className="text-foreground-500">{s.label}</dt>
          <dd
            className={`font-semibold tabular-nums ${s.value > 0 ? s.className : 'text-foreground-600'}`}
          >
            {s.value}
          </dd>
        </div>
      ))}
    </dl>
  )
}

// meta: 표지·개정 이력 변경 (분석 응답 view.meta). 판정·요약용 rows 에는 없어서 따로 받아 맨 위에 보여 준다
function ChangeList({ rows, meta = [] }: { rows: ChangeRow[]; meta?: ParagraphDiff[] }) {
  const groups = groupByLocation(rows)
  const [expanded, setExpanded] = useState(false)
  const visible = expanded ? groups : groups.slice(0, INITIAL_GROUPS)
  const hidden = groups.length - visible.length

  return (
    <div className="@container border-t border-background-700/60">
      <SplitLegend oldLabel="이전" newLabel="올린 파일" hint="바뀐 글자만 색으로 표시" />
      {/* 위치 묶음마다 카드로 나누고 사이를 띄운다 (묶음이 많아도 경계가 보이게) */}
      <div className="space-y-3 p-4">
        <MetaSection meta={meta} />
        {rows.length === 0 && (
          <p className="px-1 py-6 text-center text-small text-foreground-400">
            본문은 HEAD와 같습니다. 문서 정보(표지·개정 이력)만 바뀌었어요.
          </p>
        )}
        {visible.map((group, i) => (
          <section key={`${group.location}-${i}`} aria-label={group.location} className={DIFF_CARD}>
            <GroupHeader group={group} />
            {group.rows.map((row, j) => (
              <div key={`${row.항목}-${j}`}>
                <ChangeLines row={row} />
              </div>
            ))}
          </section>
        ))}
        {hidden > 0 && (
          <button
            type="button"
            onClick={() => setExpanded(true)}
            className="flex w-full cursor-pointer items-center justify-center gap-1 rounded-lg border border-dashed border-background-600/70 py-2.5 text-small text-foreground-400 transition hover:bg-background-800/40 hover:text-foreground-100"
          >
            <i className="ri-arrow-down-s-line text-body" /> 나머지 {hidden}곳 더 보기
          </button>
        )}
      </div>
    </div>
  )
}

export default memo(ChangeList)
