import type { Part } from './wordDiff'

// 파서가 원문 서식 중 '변경 표시'만 글에 남긴다: 취소선 ~~…~~, 빨간 글씨 <red>…</red>
// (26.11 파이프라인 팀 합의: 둘 다 변경). 화면은 기호를 떼고 글자마다 서식을 기억해 둔다
const MARK = /~~|<\/?red>/g

export interface Style {
  strike: boolean
  red: boolean
}

export interface MarkedText {
  plain: string // 기호를 뗀 글 (낱말 비교는 이 글로 한다)
  styles: Style[] // plain 글자마다의 서식
  source: number[] // plain 글자마다 원래 글에서의 위치
}

export function parseMarks(text: string): MarkedText {
  let plain = ''
  const styles: Style[] = []
  const source: number[] = []
  let strike = false
  let red = false
  let pos = 0
  const take = (end: number) => {
    plain += text.slice(pos, end)
    for (let k = pos; k < end; k++) {
      styles.push({ strike, red })
      source.push(k)
    }
  }
  for (const m of text.matchAll(MARK)) {
    take(m.index)
    if (m[0] === '~~') strike = !strike
    else red = m[0] === '<red>'
    pos = m.index + m[0].length
  }
  take(text.length)
  return { plain, styles, source }
}

// 서버가 준 바뀐 구간(원래 글 기준)을 기호를 뗀 글 기준의 조각으로 옮긴다.
// 기호만 바뀐 구간은 사라지므로 서식만 그은 변경은 강조 없이 서식으로만 보인다
export function markPieces(pieces: Part[]): { marked: MarkedText; parts: Part[] } {
  const changed = pieces.flatMap((p) => Array.from(p.text, () => p.changed))
  const marked = parseMarks(pieces.map((p) => p.text).join(''))
  const parts: Part[] = []
  for (let k = 0; k < marked.plain.length; k++) {
    const flag = changed[marked.source[k]] ?? false
    const last = parts[parts.length - 1]
    if (last && last.changed === flag) last.text += marked.plain[k]
    else parts.push({ text: marked.plain[k], changed: flag })
  }
  return { marked, parts }
}

// 글은 그대로 두고 표시만 새로 그었을 때의 유형 이름 (백엔드 diff._marked_kind와 같은 기준)
export function markKind(before: string, after: string): string | null {
  const squash = (text: string) => parseMarks(text).plain.replace(/[\s\p{P}]+/gu, '')
  if (before === after || squash(before) !== squash(after)) return null
  const count = (text: string, mark: string) => text.split(mark).length - 1
  if (count(after, '~~') > count(before, '~~')) return '삭제 표시(취소선)'
  if (count(after, '<red>') > count(before, '<red>')) return '변경 표시(빨간 글씨)'
  return null
}
