// 파일명 비교용: 확장자·버전 표기(v2, ver1.3)·최종/final·기호·공백을 빼고 NFC 소문자로 맞춘다
function nameKey(name: string) {
  return name
    .normalize('NFC')
    .toLowerCase()
    .replace(/\.[a-z0-9]+$/, '')
    .replace(/(ver|v)\s?\d+(\.\d+)*/g, '')
    .replace(/최종|수정본|사본|final|copy/g, '')
    .replace(/[^\p{L}\p{N}]/gu, '')
}

function bigrams(text: string) {
  const grams = new Map<string, number>()
  for (let i = 0; i < text.length - 1; i++) {
    const gram = text.slice(i, i + 2)
    grams.set(gram, (grams.get(gram) ?? 0) + 1)
  }
  return grams
}

// 0~1. 같은 이름 1, 한쪽이 다른 쪽을 포함하면 0.9, 그 외는 글자쌍 겹침(Dice)
export function nameSimilarity(a: string, b: string) {
  const x = nameKey(a)
  const y = nameKey(b)
  if (!x || !y) return 0
  if (x === y) return 1
  if (x.length >= 2 && y.length >= 2 && (x.includes(y) || y.includes(x))) return 0.9
  const gx = bigrams(x)
  const gy = bigrams(y)
  let overlap = 0
  for (const [gram, count] of gx) overlap += Math.min(count, gy.get(gram) ?? 0)
  const total = Math.max(1, x.length - 1 + (y.length - 1))
  return (2 * overlap) / total
}
