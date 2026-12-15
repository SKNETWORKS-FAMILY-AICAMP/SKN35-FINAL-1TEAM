// 히어로 3D 장면의 큐브 27개 설계값.
// 모두 같은 크기의 큐브가 화면 가장자리에 흩어져 있다가 3×3×3 큐브 하나로 모인다.
//  - 출발 위치(origin): 화면을 9×6 칸으로 나누고, 가운데 글자 영역 칸을 뺀 칸에 하나씩 둔다
//  - 모이는 순서(delay): 완성 큐브의 가운데에 가까운 조각부터 먼저 모인다.
//    거리 대신 '순번'으로 0~1 에 고르게 펴서, 스크롤을 시작하자마자 누군가는 움직이게 한다
//  - 재질(tone): 0·1 다크/미드 티타늄, 2 폴리시드 메탈, 3 스모크 글래스, 4 에너지 코어

export const GRID = 3
export const COUNT = GRID * GRID * GRID
export const STEP = 1.06 // 조각 크기 1 + 틈 0.06

export interface ModuleSpec {
  id: number
  tone: 0 | 1 | 2 | 3 | 4
  target: [number, number, number] // 완성 큐브 안의 자리 (그룹 좌표)
  origin: [number, number, number] // 출발 위치: u(0~1, 왼→오), v(0~1, 위→아래), z(카메라 쪽 +)
  rot: [number, number, number] // 출발 회전 (라디안)
  swirl: number // 이동 경로가 옆으로 휘는 정도 (±)
  lift: number // 이동 중간에 카메라 쪽으로 떠오르는 정도
  delay: number // 0 = 가장 먼저, 1 = 가장 늦게
  phase: number // 흔들림 위상
  glow: number // 모서리 발광 세기 0~1
}

function mulberry32(seed: number) {
  let a = seed
  return () => {
    a |= 0
    a = (a + 0x6d2b79f5) | 0
    let t = Math.imul(a ^ (a >>> 15), 1 | a)
    t = (t + Math.imul(t ^ (t >>> 7), 61 | t)) ^ t
    return ((t ^ (t >>> 14)) >>> 0) / 4294967296
  }
}

// 에너지 코어: 가운데(흩어져 있을 때만 보인다) + 완성 큐브의 위·앞 모서리 둘
const CORE = new Set([13, 8, 26])
// 스모크 글래스 4개, 폴리시드 메탈 5개
const GLASS = new Set([2, 6, 20, 24])
const POLISHED = new Set([0, 10, 16, 18, 22])

// 출발 칸: 9×6 칸 중 가운데 글자 영역(가로 3~5칸, 세로 2~3칸)을 뺀 칸
const COLS = 9
const ROWS = 6
function edgeCells() {
  const cells: [number, number][] = []
  for (let r = 0; r < ROWS; r += 1) {
    for (let c = 0; c < COLS; c += 1) {
      const inText = c >= 2 && c <= 6 && r >= 2 && r <= 3
      if (!inText) cells.push([c, r])
    }
  }
  return cells
}

export function buildModules(): ModuleSpec[] {
  const rand = mulberry32(7)
  const cells = edgeCells()
  // 칸을 섞어 27개를 고른다 (매번 같은 배치가 나오도록 고정 시드)
  for (let i = cells.length - 1; i > 0; i -= 1) {
    const j = Math.floor(rand() * (i + 1))
    ;[cells[i], cells[j]] = [cells[j], cells[i]]
  }

  const half = (GRID - 1) / 2
  // 가운데에서 먼 순(약간 섞어서)으로 순번을 매겨 delay 를 0~1 에 고르게 편다
  const order = Array.from({ length: COUNT }, (_, id) => {
    const x = Math.floor(id / (GRID * GRID))
    const y = Math.floor(id / GRID) % GRID
    const z = id % GRID
    return { id, key: Math.hypot(x - half, y - half, z - half) + rand() * 0.6 }
  }).sort((a, b) => a.key - b.key)
  const delayOf = new Array<number>(COUNT)
  order.forEach(({ id }, rank) => {
    delayOf[id] = rank / (COUNT - 1)
  })
  return Array.from({ length: COUNT }, (_, id) => {
    const x = Math.floor(id / (GRID * GRID))
    const y = Math.floor(id / GRID) % GRID
    const z = id % GRID
    const target: [number, number, number] = [(x - half) * STEP, (y - half) * STEP, (z - half) * STEP]

    const [c, r] = cells[id]
    const u = 0.05 + ((c + 0.2 + rand() * 0.6) / COLS) * 0.9
    const v = 0.08 + ((r + 0.2 + rand() * 0.6) / ROWS) * 0.84
    const depth = -7 + rand() * 10 // -7(멀리) ~ 3(가까이)

    const delay = delayOf[id]

    const tone: ModuleSpec['tone'] = CORE.has(id)
      ? 4
      : GLASS.has(id)
        ? 3
        : POLISHED.has(id)
          ? 2
          : rand() < 0.5
            ? 0
            : 1

    return {
      id,
      tone,
      target,
      origin: [u, v, depth],
      rot: [(rand() - 0.5) * 2.2, (rand() - 0.5) * 2.2, (rand() - 0.5) * 1.4],
      swirl: (rand() < 0.5 ? -1 : 1) * (0.12 + rand() * 0.2),
      lift: 1.5 + rand() * 2.5,
      delay,
      phase: rand() * Math.PI * 2,
      glow: tone === 4 ? 1 : tone === 3 ? 0.6 : rand() * 0.35,
    }
  })
}
