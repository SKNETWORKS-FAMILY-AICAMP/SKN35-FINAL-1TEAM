// 어절(띄어쓰기) 단위로 이전·이후 글을 맞춰 보고 바뀐 어절을 표시한다.
// 문서 업로드 변경 목록과 변경 보기의 표 칸처럼 서버가 바뀐 구간을 주지 않는 곳에서 쓴다

export interface Part {
  text: string
  changed: boolean
}

// 어절(띄어쓰기) 단위로 이전·이후 글을 맞춰 보고 바뀐 어절만 표시한다.
// 너무 길거나 거의 다 바뀌었으면 강조가 오히려 방해라 null(통째로 보여 주기)
export function wordDiff(before: string, after: string): [Part[], Part[]] | null {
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
