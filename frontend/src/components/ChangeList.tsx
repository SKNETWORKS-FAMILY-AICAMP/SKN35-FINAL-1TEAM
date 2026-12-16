import { useState } from 'react'

import type { ChangeRow } from '../api/documents'
import { MaskedText } from './AnalysisNotices'

// 변경 제출 화면의 변경 목록. 코드 리뷰 diff 처럼 위치별 머리줄 + 한 줄씩 −/+ 로 보여 준다.
// 줄마다 상자를 씌우지 않고, 바뀐 낱말만 강조해 무엇이 달라졌는지 바로 읽히게 한다.

// "수정 (표현 수정)" 처럼 뒤에 붙는 말을 떼고 앞 낱말만 본다
const changeKind = (row: ChangeRow) => row.유형.split(' ')[0]

const squash = (text: string) => text.normalize('NFC').replace(/\s+/g, ' ').trim()

// 표의 행 이름(첫 열)이 바뀌면 그 행의 칸을 모두 내려 준다. 그중 값이 그대로인 칸은 바뀐 줄로 세지 않는다
const isSameValue = (row: ChangeRow) =>
  Boolean(row.항목) &&
  (changeKind(row) === '수정' || changeKind(row) === '이동') &&
  squash(row['이전 값']) === squash(row['이후 값'])

interface Part {
  text: string
  changed: boolean
}

// 어절(띄어쓰기) 단위로 이전·이후 글을 맞춰 보고 바뀐 어절만 표시한다.
// 너무 길거나 거의 다 바뀌었으면 강조가 오히려 방해라 null(통째로 보여 주기)
function wordDiff(before: string, after: string): [Part[], Part[]] | null {
  const a = before.split(/(\s+)/).filter(Boolean)
  const b = after.split(/(\s+)/).filter(Boolean)
  if (a.length * b.length > 200_000) return null
  const n = a.length
  const m = b.length
  const dp = Array.from({ length: n + 1 }, () => new Uint32Array(m + 1))
  for (let i = n - 1; i >= 0; i--) {
    for (let j = m - 1; j >= 0; j--) {
      dp[i][j] = a[i] === b[j] ? dp[i + 1][j + 1] + 1 : Math.max(dp[i + 1][j], dp[i][j + 1])
    }
  }
  const words = (list: string[]) => list.filter((t) => t.trim()).length
  const common = (() => {
    let count = 0
    let i = 0
    let j = 0
    while (i < n && j < m) {
      if (a[i] === b[j]) {
        if (a[i].trim()) count++
        i++
        j++
      } else if (dp[i + 1][j] >= dp[i][j + 1]) i++
      else j++
    }
    return count
  })()
  if (common < Math.max(words(a), words(b)) * 0.3) return null

  const oldParts: Part[] = []
  const newParts: Part[] = []
  const push = (parts: Part[], text: string, changed: boolean) => {
    const last = parts[parts.length - 1]
    // 바뀐 어절 사이 띄어쓰기는 같이 묶어 강조가 끊기지 않게 한다
    const merged = changed || (!text.trim() && last?.changed)
    if (last && last.changed === merged) last.text += text
    else parts.push({ text, changed: merged })
  }
  let i = 0
  let j = 0
  while (i < n || j < m) {
    if (i < n && j < m && a[i] === b[j]) {
      push(oldParts, a[i++], false)
      push(newParts, b[j++], false)
    } else if (j < m && (i >= n || dp[i][j + 1] >= dp[i + 1][j])) {
      push(newParts, b[j++], true)
    } else {
      push(oldParts, a[i++], true)
    }
  }
  return [oldParts, newParts]
}

function Marked({ parts, side }: { parts: Part[]; side: 'old' | 'new' }) {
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

type LineTone = 'add' | 'del' | 'context'

const LINE_STYLE: Record<LineTone, { row: string; sign: string; text: string; mark: string }> = {
  add: {
    row: 'diff-line-add',
    sign: 'diff-sign-add',
    text: 'text-foreground-50',
    mark: '+',
  },
  del: {
    row: 'diff-line-del',
    sign: 'diff-sign-del',
    text: 'text-foreground-300',
    mark: '−',
  },
  context: { row: '', sign: 'text-foreground-600', text: 'text-foreground-500', mark: '' },
}

function Line({
  tone,
  field,
  title,
  children,
}: {
  tone: LineTone
  field?: string
  title?: string
  children: React.ReactNode
}) {
  const style = LINE_STYLE[tone]
  return (
    <div className={`grid grid-cols-[36px_minmax(0,1fr)] ${style.row}`} title={title}>
      <span
        aria-hidden
        className={`select-none pt-2 text-center text-body font-medium tabular-nums ${style.sign}`}
      >
        {style.mark}
      </span>
      <p className={`break-words py-2 pr-5 text-body leading-[1.7] ${style.text}`}>
        <span className="sr-only">
          {tone === 'add' ? '추가된 글: ' : tone === 'del' ? '삭제된 글: ' : '그대로: '}
        </span>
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
      <Line tone="add" field={field}>
        <MaskedText text={after} />
      </Line>
    )
  }
  if (kind === '삭제') {
    return (
      <Line tone="del" field={field}>
        <MaskedText text={before} />
      </Line>
    )
  }
  const diff = before && after ? wordDiff(before, after) : null
  return (
    <>
      {before && (
        <Line tone="del" field={field}>
          {diff ? <Marked parts={diff[0]} side="old" /> : <MaskedText text={before} />}
        </Line>
      )}
      {after && (
        <Line tone="add" field={field}>
          {diff ? <Marked parts={diff[1]} side="new" /> : <MaskedText text={after} />}
        </Line>
      )}
    </>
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
    <div className="border-t border-background-700/60">
      {visible.map((group, i) => (
        <section key={`${group.location}-${i}`} aria-label={group.location}>
          <div className="flex items-center gap-3 border-b border-background-700/60 bg-background-800/50 px-5 py-2">
            <i className="ri-map-pin-line text-small text-foreground-600" aria-hidden />
            <span className="min-w-0 truncate text-small font-medium text-foreground-200">
              {group.location || '위치 정보 없음'}
            </span>
            <span className="ml-auto shrink-0 text-caption text-foreground-500">
              {groupLabel(group.rows)}
            </span>
          </div>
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
