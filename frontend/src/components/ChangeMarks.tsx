import { Fragment } from 'react'

import { MaskedText } from './AnalysisNotices'
import { type MarkedText, type Style } from './markedText'
import type { Part } from './wordDiff'

// 취소선·빨간 글씨 변경 표시를 기호(~~, <red>) 대신 실제 서식으로 그린다 (글 해석은 markedText.ts)

const styleClass = ({ strike, red }: Style) =>
  [strike && 'line-through decoration-2', red && 'text-red-400'].filter(Boolean).join(' ')

// plain[start, start + text.length) 구간을 서식이 같은 조각으로 나눠 그린다
function StyledRun({ text, start, styles }: { text: string; start: number; styles: Style[] }) {
  const runs: { text: string; className: string }[] = []
  for (let k = 0; k < text.length; k++) {
    const className = styleClass(styles[start + k] ?? { strike: false, red: false })
    const last = runs[runs.length - 1]
    if (last && last.className === className) last.text += text[k]
    else runs.push({ text: text[k], className })
  }
  return (
    <>
      {runs.map((run, i) =>
        run.className ? (
          <span key={i} className={run.className}>
            <MaskedText text={run.text} />
          </span>
        ) : (
          <MaskedText key={i} text={run.text} />
        ),
      )}
    </>
  )
}

// 변경 표시가 있는 글 통째로
export function MarkedPlain({ marked }: { marked: MarkedText }) {
  return <StyledRun text={marked.plain} start={0} styles={marked.styles} />
}

// 낱말 비교 결과(parts, plain 기준)에 바뀐 낱말 강조와 변경 표시 서식을 함께 입힌다
export function MarkedParts({
  parts,
  marked,
  side,
}: {
  parts: Part[]
  marked: MarkedText
  side: 'old' | 'new'
}) {
  // 조각마다 plain 안 시작 위치
  const starts = parts.reduce<number[]>(
    (acc, _, i) => [...acc, i ? acc[i - 1] + parts[i - 1].text.length : 0],
    [],
  )
  return (
    <>
      {parts.map((p, i) => {
        const run = <StyledRun text={p.text} start={starts[i]} styles={marked.styles} />
        return p.changed && p.text.trim() ? (
          <span key={i} className={side === 'old' ? 'diff-mark-del' : 'diff-mark-ins'}>
            {run}
          </span>
        ) : (
          <Fragment key={i}>{run}</Fragment>
        )
      })}
    </>
  )
}
