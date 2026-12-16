import { useState } from 'react'

import type { ChangeRow } from '../api/documents'
import { MaskedText } from './AnalysisNotices'
import Line, { DiffHeader, Marked, SplitLegend, SplitRow } from './DiffLine'
import { wordDiff } from './wordDiff'

// 문서 업로드 화면의 변경 목록. 코드 리뷰 diff 처럼 위치별 머리줄 + 왼쪽 이전 / 오른쪽 이후로 나란히 보여 준다.
// 줄마다 상자를 씌우지 않고, 바뀐 낱말만 강조해 무엇이 달라졌는지 바로 읽히게 한다.

// "수정 (표현 수정)" 처럼 뒤에 붙는 말을 떼고 앞 낱말만 본다
const changeKind = (row: ChangeRow) => row.유형.split(' ')[0]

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

  if (isSameValue(row)) {
    return (
      <Line tone="context" field={field} title="행 이름이 바뀌어 같은 행의 칸을 함께 보여 줍니다">
        <MaskedText text={after} />
      </Line>
    )
  }
  if (kind === '추가') {
    return (
      <SplitRow
        after={
          <Line tone="add" field={field}>
            <MaskedText text={after} />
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
            <MaskedText text={before} />
          </Line>
        }
      />
    )
  }
  const diff = before && after ? wordDiff(before, after) : null
  return (
    <SplitRow
      before={
        before && (
          <Line tone="del" field={field}>
            {diff ? <Marked parts={diff[0]} side="old" /> : <MaskedText text={before} />}
          </Line>
        )
      }
      after={
        after && (
          <Line tone="add" field={field}>
            {diff ? <Marked parts={diff[1]} side="new" /> : <MaskedText text={after} />}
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

function groupLabel(rows: ChangeRow[]) {
  const counts = new Map<string, number>()
  for (const row of rows) {
    if (isSameValue(row)) continue
    const label = row.유형
    counts.set(label, (counts.get(label) ?? 0) + 1)
  }
  return [...counts].map(([label, n]) => (n > 1 ? `${label} ${n}` : label)).join(' · ')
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

function ChangeList({ rows }: { rows: ChangeRow[] }) {
  const groups = groupByLocation(rows)
  const [expanded, setExpanded] = useState(false)
  const visible = expanded ? groups : groups.slice(0, INITIAL_GROUPS)
  const hidden = groups.length - visible.length

  return (
    <div className="@container border-t border-background-700/60">
      <SplitLegend oldLabel="이전" newLabel="올린 파일" hint="바뀐 글자만 색으로 표시" />
      {visible.map((group, i) => (
        <section key={`${group.location}-${i}`} aria-label={group.location}>
          <DiffHeader location={group.location} extra={groupLabel(group.rows)} />
          <div className="divide-y divide-background-700/40 border-b border-background-700/60">
            {group.rows.map((row, j) => (
              <div key={`${row.항목}-${j}`}>
                <ChangeLines row={row} />
              </div>
            ))}
          </div>
        </section>
      ))}
      {hidden > 0 && (
        <button
          type="button"
          onClick={() => setExpanded(true)}
          className="flex w-full cursor-pointer items-center justify-center gap-1 py-3 text-small text-foreground-400 transition hover:bg-background-800/40 hover:text-foreground-100"
        >
          <i className="ri-arrow-down-s-line text-body" /> 나머지 {hidden}곳 더 보기
        </button>
      )}
    </div>
  )
}

export default ChangeList
