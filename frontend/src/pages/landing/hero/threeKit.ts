import * as THREE from 'three'

// 랜딩 3D 장면(첫 화면 큐브, 플랫폼 섹션 큐브)이 같이 쓰는 도구

// 고정 시드 난수: 새로고침해도 같은 배치가 나온다
export function mulberry32(seed: number) {
  let a = seed
  return () => {
    a |= 0
    a = (a + 0x6d2b79f5) | 0
    let t = Math.imul(a ^ (a >>> 15), 1 | a)
    t = (t + Math.imul(t ^ (t >>> 7), 61 | t)) ^ t
    return ((t ^ (t >>> 14)) >>> 0) / 4294967296
  }
}

export const clamp01 = (v: number) => Math.min(1, Math.max(0, v))
export const easeInOutCubic = (t: number) =>
  t < 0.5 ? 4 * t * t * t : 1 - (-2 * t + 2) ** 3 / 2
export const easeOutCubic = (t: number) => 1 - (1 - t) ** 3

export const isSmallScreen = () => window.matchMedia('(max-width: 767px)').matches

// WebGL 을 못 쓰면 null (호출한 쪽이 대체 화면을 보여 준다)
export function createRenderer(host: HTMLElement, small: boolean): THREE.WebGLRenderer | null {
  let renderer: THREE.WebGLRenderer
  try {
    renderer = new THREE.WebGLRenderer({
      antialias: !small,
      alpha: true,
      powerPreference: 'high-performance',
    })
  } catch {
    return null
  }
  renderer.setPixelRatio(Math.min(window.devicePixelRatio, small ? 1.5 : 2))
  renderer.toneMapping = THREE.ACESFilmicToneMapping
  renderer.outputColorSpace = THREE.SRGBColorSpace
  renderer.domElement.style.display = 'block'
  host.appendChild(renderer.domElement)
  return renderer
}

// 가운데가 밝고 가장자리로 사라지는 빛 번짐 텍스처 (발광 큐브·입자에 쓴다)
export function createGlowTexture(color = '160, 220, 255') {
  const size = 128
  const canvas = document.createElement('canvas')
  canvas.width = size
  canvas.height = size
  const ctx = canvas.getContext('2d')!
  const g = ctx.createRadialGradient(size / 2, size / 2, 0, size / 2, size / 2, size / 2)
  g.addColorStop(0, `rgba(${color}, 1)`)
  g.addColorStop(0.25, `rgba(${color}, 0.45)`)
  g.addColorStop(1, `rgba(${color}, 0)`)
  ctx.fillStyle = g
  ctx.fillRect(0, 0, size, size)
  const texture = new THREE.CanvasTexture(canvas)
  texture.colorSpace = THREE.SRGBColorSpace
  return texture
}

// 화면에 보이고 탭이 열려 있을 때만 그린다 (배터리). 정리 함수를 돌려준다
export function runWhileVisible(
  host: HTMLElement,
  draw: (time: number) => void,
  enabled: boolean,
): () => void {
  let frame = 0
  let visible = true
  const loop = (time: number) => {
    draw(time)
    frame = requestAnimationFrame(loop)
  }
  const start = () => {
    if (!frame && visible && !document.hidden && enabled) frame = requestAnimationFrame(loop)
  }
  const stop = () => {
    cancelAnimationFrame(frame)
    frame = 0
  }
  const io = new IntersectionObserver(([entry]) => {
    visible = entry.isIntersecting
    if (visible) start()
    else stop()
  })
  io.observe(host)
  const onVisibility = () => (document.hidden ? stop() : start())
  document.addEventListener('visibilitychange', onVisibility)
  start()
  return () => {
    stop()
    io.disconnect()
    document.removeEventListener('visibilitychange', onVisibility)
  }
}

// 그릇 크기에 맞춰 캔버스와 카메라 비율을 맞춘다
export function fitToHost(
  host: HTMLElement,
  renderer: THREE.WebGLRenderer,
  camera: THREE.PerspectiveCamera,
): boolean {
  const { clientWidth: w, clientHeight: h } = host
  if (w === 0 || h === 0) return false
  renderer.setSize(w, h, false)
  renderer.domElement.style.width = `${w}px`
  renderer.domElement.style.height = `${h}px`
  camera.aspect = w / h
  camera.updateProjectionMatrix()
  return true
}

// 스튜디오 반사 환경: 어두운 방에 밝은 조명 띠 몇 개만 둔다.
// 금속은 비치는 것이 있어야 금속처럼 보인다. 고르게 밝은 방(RoomEnvironment)은
// 반사가 뭉개져 평평한 회색 상자처럼 보이므로, 대비가 큰 띠 조명으로 모서리와 면에 하이라이트를 만든다.
export function createStudioEnvironment(renderer: THREE.WebGLRenderer) {
  const studio = new THREE.Scene()
  studio.background = new THREE.Color(0x020409)
  const geo = new THREE.PlaneGeometry(1, 1)
  const materials: THREE.Material[] = []
  const strip = (
    color: number,
    power: number,
    pos: [number, number, number],
    size: [number, number],
    lookAt: [number, number, number] = [0, 0, 0],
  ) => {
    const material = new THREE.MeshBasicMaterial({
      color: new THREE.Color(color).multiplyScalar(power),
      side: THREE.DoubleSide,
    })
    materials.push(material)
    const mesh = new THREE.Mesh(geo, material)
    mesh.position.set(...pos)
    mesh.scale.set(size[0], size[1], 1)
    mesh.lookAt(...lookAt)
    studio.add(mesh)
  }
  strip(0xffffff, 6, [0, 9, 2], [10, 3]) // 위쪽 소프트박스: 윗면 하이라이트
  strip(0xe8f1ff, 9, [-9, 2, 4], [0.8, 12]) // 왼쪽 가는 띠: 세로 모서리의 날카로운 빛
  strip(0x67e8f9, 5, [8, 1, -6], [1.2, 10]) // 오른쪽 뒤 시안 띠: 역광 모서리
  strip(0x2563eb, 1.4, [0, -8, 3], [14, 4]) // 아래 푸른 반사
  strip(0xffffff, 3, [4, 4, 10], [3, 1.2]) // 앞쪽 작은 띠: 앞면 반짝임
  strip(0x9fb4d8, 0.8, [0, 3, 12], [18, 9]) // 카메라 쪽 흐린 면: 앞면에 은은한 그라데이션
  strip(0x8fa6cc, 0.9, [-10, 1, 8], [10, 12]) // 왼쪽 앞 흐린 면: 왼쪽 면이 검게 죽지 않게

  const pmrem = new THREE.PMREMGenerator(renderer)
  const texture = pmrem.fromScene(studio, 0.02).texture
  geo.dispose()
  materials.forEach((m) => m.dispose())
  return {
    texture,
    dispose: () => {
      texture.dispose()
      pmrem.dispose()
    },
  }
}

// 헤어라인(가로 결) 금속 질감: 거칠기 지도로 써서 반사에 결이 생기게 한다
export function createBrushedTexture(seed = 11) {
  const size = 256
  const canvas = document.createElement('canvas')
  canvas.width = size
  canvas.height = size
  const ctx = canvas.getContext('2d')!
  ctx.fillStyle = 'rgb(150,150,150)'
  ctx.fillRect(0, 0, size, size)
  const rand = mulberry32(seed)
  for (let i = 0; i < 900; i++) {
    const v = Math.floor(128 + rand() * 44)
    ctx.fillStyle = `rgba(${v},${v},${v},${0.2 + rand() * 0.35})`
    ctx.fillRect(rand() * size - 40, rand() * size, 40 + rand() * 220, 1)
  }
  const texture = new THREE.CanvasTexture(canvas)
  texture.wrapS = THREE.RepeatWrapping
  texture.wrapT = THREE.RepeatWrapping
  return texture
}

// 가는 빛 고리 (dashes > 0 이면 끊어진 고리)
export function createRingTexture(dashes = 0) {
  const size = 512
  const canvas = document.createElement('canvas')
  canvas.width = size
  canvas.height = size
  const ctx = canvas.getContext('2d')!
  const c = size / 2
  const r = size * 0.42
  ctx.strokeStyle = 'rgba(150, 215, 255, 1)'
  ctx.shadowColor = 'rgba(80, 170, 255, 1)'
  ctx.shadowBlur = 18
  ctx.lineWidth = dashes ? 3 : 2
  if (dashes) {
    const seg = (Math.PI * 2) / dashes
    for (let i = 0; i < dashes; i++) {
      ctx.beginPath()
      ctx.arc(c, c, r, i * seg, i * seg + seg * 0.55)
      ctx.stroke()
    }
  } else {
    ctx.beginPath()
    ctx.arc(c, c, r, 0, Math.PI * 2)
    ctx.stroke()
  }
  const texture = new THREE.CanvasTexture(canvas)
  texture.colorSpace = THREE.SRGBColorSpace
  return texture
}

// 가운데에서 퍼지는 빛줄기
export function createRaysTexture(count = 28, seed = 5) {
  const size = 512
  const canvas = document.createElement('canvas')
  canvas.width = size
  canvas.height = size
  const ctx = canvas.getContext('2d')!
  const c = size / 2
  const rand = mulberry32(seed)
  ctx.globalCompositeOperation = 'lighter'
  for (let i = 0; i < count; i++) {
    const angle = rand() * Math.PI * 2
    const width = 0.01 + rand() * 0.035
    const g = ctx.createRadialGradient(c, c, 0, c, c, c)
    const a = 0.12 + rand() * 0.25
    g.addColorStop(0, `rgba(120, 190, 255, ${a})`)
    g.addColorStop(1, 'rgba(120, 190, 255, 0)')
    ctx.fillStyle = g
    ctx.beginPath()
    ctx.moveTo(c, c)
    ctx.arc(c, c, c, angle - width, angle + width)
    ctx.closePath()
    ctx.fill()
  }
  const texture = new THREE.CanvasTexture(canvas)
  texture.colorSpace = THREE.SRGBColorSpace
  return texture
}
