import { useEffect, useRef, type RefObject } from 'react'
import * as THREE from 'three'
import { RoundedBoxGeometry } from 'three/examples/jsm/geometries/RoundedBoxGeometry.js'

import {
  clamp01,
  createBrushedTexture,
  createGlowTexture,
  createRaysTexture,
  createRingTexture,
  createStudioEnvironment,
  createRenderer,
  easeInOutCubic,
  fitToHost,
  isSmallScreen,
  mulberry32,
  runWhileVisible,
} from './threeKit'

// 흩어진 큐브들이 스크롤에 따라 3×3×3 큐브 하나로 모인다.
// "흩어진 산출물이 하나의 기준(HEAD)이 된다"는 제품 설명을 그대로 옮긴 장면이다.
//  - 핵심 큐브 27개: 크기가 제각각인 채 흩어져 있다가 같은 크기로 제자리에 모인다
//  - 배경 큐브: 모일 때 바깥으로 빠지며 사라진다
//  - 유리 발광 큐브: 반투명 껍질 안에 빛나는 작은 큐브
//  - 스파크: 흩어져 있을 때 가까운 큐브 사이에 잠깐씩 튄다
//  - 빛 입자: 다 모이면 주변에 떠 있다

interface CubeAssemblyProps {
  progress: RefObject<number> // 0 = 흩어짐, 1 = 완성. 매 프레임 읽는다 (리렌더 없이)
  reducedMotion: boolean // 동작 줄이기: 완성된 큐브를 정지 화면으로 보여 준다
  onReady: () => void // 첫 프레임을 그린 뒤 (캔버스를 서서히 드러낸다)
  onFail: () => void // WebGL 을 못 쓰는 환경 (대체 이미지를 보여 준다)
}

const GRID = 3
const SIZE = 1
const GAP = 0.08
const STEP = SIZE + GAP
// 발광(유리) 큐브: 영상처럼 4개 안팎. 완성 큐브의 위·앞·왼쪽 모서리, 오른쪽 면 가운데, 왼쪽 면 위
const GLOW_CORE = new Set([24, 5, 15])
const MAX_DELAY = 0.35 // 큐브마다 출발 시점을 이만큼 흩어 놓는다

const ASSEMBLE_START = 0.05 // 진행률 중 모이기 시작하는 지점
const ASSEMBLE_END = 0.86 // 5.2화면 높이 구간(스크롤 4.2화면)에서 약 3.4화면을 내려야 완성 (HeroSection COMPLETE_AT 과 같게)

interface Piece {
  scatterPos: THREE.Vector3
  scatterPosNarrow: THREE.Vector3 // 세로 화면용: 글자 위아래 띠에만 흩는다
  scatterRot: THREE.Quaternion
  scatterScale: number
  homePos: THREE.Vector3 | null // 배경 큐브는 null (모일 때 바깥으로 빠진다)
  delay: number
  phase: number
  spin: THREE.Vector3
  glow: boolean
}

// 영상처럼 큐브는 모두 같은 크기다. 멀고 가까움(z)만으로 크기 차이가 나게 한다.
// 화면을 칸으로 나눠 칸마다 하나씩 두어 고르게 흩고, 글자 뒤 칸의 큐브는 멀리 보내 작고 흐리게 보이게 한다.
function buildPieces(extraCount: number): Piece[] {
  const rand = mulberry32(20261214)
  const pieces: Piece[] = []
  const offset = ((GRID - 1) * STEP) / 2
  const total = GRID ** 3 + extraCount

  // 8×4 칸 (모바일은 extraCount 가 작아 앞쪽 칸만 쓴다)
  const COLS = 8
  const ROWS = 4
  const X0 = -10.5
  const X1 = 10.5
  const Y0 = -4.9
  const Y1 = 3.9 // 맨 위 메뉴 줄은 비운다
  const cells = Array.from({ length: COLS * ROWS }, (_, i) => i)
  for (let i = cells.length - 1; i > 0; i--) {
    const j = Math.floor(rand() * (i + 1))
    ;[cells[i], cells[j]] = [cells[j], cells[i]]
  }
  const scatter = (slot: number) => {
    const cell = cells[slot % cells.length]
    const cx = cell % COLS
    const cy = Math.floor(cell / COLS)
    const sx = X0 + ((cx + 0.2 + rand() * 0.6) / COLS) * (X1 - X0)
    const sy = Y0 + ((cy + 0.2 + rand() * 0.6) / ROWS) * (Y1 - Y0)
    const behindText = Math.abs(sx) < 4.6 && Math.abs(sy) < 2.6
    const sz = behindText ? -9 + rand() * 3 : -6 + rand() * 7.5
    return new THREE.Vector3(sx, sy, sz)
  }
  const narrow = (i: number) =>
    new THREE.Vector3(
      (rand() * 2 - 1) * 3.4,
      i % 2 === 0 ? 3.7 + rand() * 2.1 : -(3.9 + rand() * 2.6),
      -4 + rand() * 4,
    )
  const randomRot = () =>
    new THREE.Quaternion().setFromEuler(
      new THREE.Euler(rand() * Math.PI * 2, rand() * Math.PI * 2, rand() * Math.PI * 2),
    )
  const spin = () =>
    new THREE.Vector3(rand() - 0.5, rand() - 0.5, rand() - 0.5).multiplyScalar(0.35)

  for (let i = 0; i < total; i++) {
    const core = i < GRID ** 3
    const x = i % GRID
    const y = Math.floor(i / GRID) % GRID
    const z = Math.floor(i / GRID ** 2)
    pieces.push({
      scatterPos: scatter(i),
      scatterPosNarrow: narrow(i),
      scatterRot: randomRot(),
      scatterScale: 1,
      homePos: core
        ? new THREE.Vector3(x * STEP - offset, y * STEP - offset, z * STEP - offset)
        : null,
      delay: rand() * MAX_DELAY,
      phase: rand() * Math.PI * 2,
      spin: spin(),
      glow: core ? GLOW_CORE.has(i) : i === GRID ** 3 + 1,
    })
  }
  return pieces
}

const SPARK_POINTS = 28
const SPARK_COUNT = 3

function CubeAssembly({ progress, reducedMotion, onReady, onFail }: CubeAssemblyProps) {
  const hostRef = useRef<HTMLDivElement>(null)

  useEffect(() => {
    const host = hostRef.current
    if (!host) return

    const small = isSmallScreen()
    const renderer = createRenderer(host, small)
    if (!renderer) {
      onFail()
      return
    }

    const scene = new THREE.Scene()
    const env = createStudioEnvironment(renderer)
    scene.environment = env.texture

    const camera = new THREE.PerspectiveCamera(35, 1, 0.1, 100)
    camera.position.set(0, 0, 16)

    // 반사는 환경광이, 모서리 빛은 시안 역광과 아래쪽 푸른 빛이 맡는다
    const key = new THREE.DirectionalLight(0xdfe8ff, 0.35)
    key.position.set(5, 8, 6)
    const rim = new THREE.DirectionalLight(0x22d3ee, 1.6)
    rim.position.set(-7, 2, -6)
    const under = new THREE.DirectionalLight(0x2f6bff, 0.15)
    under.position.set(2, -7, 4)
    scene.add(key, rim, under, new THREE.AmbientLight(0x6b8bb8, 0.22))

    const pieces = buildPieces(small ? 2 : 4) // 영상처럼 전체 30개 안팎
    const darkCount = pieces.filter((p) => !p.glow).length
    const glowCount = pieces.length - darkCount

    // 모서리 반경은 작게 두되 면을 3단으로 나눠, 모서리에 가는 반사광이 맺히게 한다
    const geometry = new RoundedBoxGeometry(SIZE, SIZE, SIZE, 3, 0.025)
    // 짙은 남색 금속: 헤어라인 결 위에 투명 코팅을 올려 결은 은은하고 반사는 또렷하게
    const brushed = createBrushedTexture()
    const darkMaterial = new THREE.MeshPhysicalMaterial({
      color: 0x6a7890,
      metalness: 1,
      roughness: 0.42,
      roughnessMap: brushed,
      bumpMap: brushed,
      bumpScale: 0.04,
      clearcoat: 1,
      clearcoatRoughness: 0.1,
      envMapIntensity: 1,
    })
    // 금속의 '색'은 반사율이다. 어둡게 칠하면 반사가 사라져 평면처럼 보이므로
    // 중간 밝기 강철로 두고, 어두움은 어두운 스튜디오 환경이 만든다
    const darkColor = new THREE.Color(0x6a7890)
    const assembledColor = new THREE.Color(0x5f86c4) // 완성되면 푸른 금속 톤
    const darkMesh = new THREE.InstancedMesh(geometry, darkMaterial, darkCount)

    // 유리 발광 큐브: 반투명 껍질 + 빛나는 속 큐브 + 빛 번짐
    const glassMaterial = new THREE.MeshPhysicalMaterial({
      color: 0x8cc4f0,
      metalness: 0.2,
      roughness: 0.05,
      transparent: true,
      opacity: 0.38,
      clearcoat: 1,
      clearcoatRoughness: 0.04,
      envMapIntensity: 2,
      depthWrite: false,
    })
    const coreGeometry = new THREE.BoxGeometry(0.46, 0.46, 0.46)
    const coreMaterial = new THREE.MeshBasicMaterial({ color: 0xd9f2ff })
    const glowTexture = createGlowTexture()
    const glowSpriteMaterial = new THREE.SpriteMaterial({
      map: glowTexture,
      color: 0x8fd8ff,
      transparent: true,
      opacity: 0.7,
      blending: THREE.AdditiveBlending,
      depthWrite: false,
    })
    const glowObjects = Array.from({ length: glowCount }, () => {
      const holder = new THREE.Group()
      const shell = new THREE.Mesh(geometry, glassMaterial)
      shell.renderOrder = 2
      const core = new THREE.Mesh(coreGeometry, coreMaterial)
      const sprite = new THREE.Sprite(glowSpriteMaterial)
      sprite.scale.setScalar(2.4)
      sprite.renderOrder = 3
      holder.add(core, shell, sprite)
      return holder
    })

    const group = new THREE.Group()
    group.add(darkMesh, ...glowObjects)
    scene.add(group)

    // 완성 뒤 큐브 뒤쪽 효과: 푸른 후광 + 천천히 도는 빛줄기 + 두 겹의 고리 + 퍼져 나가는 파동
    const aura = new THREE.Group()
    aura.position.z = -3.5
    scene.add(aura)
    const additive = {
      transparent: true,
      opacity: 0,
      blending: THREE.AdditiveBlending,
      depthWrite: false,
    } as const
    const planeGeometry = new THREE.PlaneGeometry(1, 1)
    const haloMaterial = new THREE.MeshBasicMaterial({ map: glowTexture, color: 0x2f6bff, ...additive })
    const halo = new THREE.Mesh(planeGeometry, haloMaterial)
    halo.scale.setScalar(13)
    const raysTexture = createRaysTexture()
    const raysMaterial = new THREE.MeshBasicMaterial({ map: raysTexture, ...additive })
    const rays = new THREE.Mesh(planeGeometry, raysMaterial)
    rays.scale.setScalar(17)
    const ringTexture = createRingTexture()
    const dashTexture = createRingTexture(36)
    const ringMaterial = new THREE.MeshBasicMaterial({ map: ringTexture, ...additive })
    const dashMaterial = new THREE.MeshBasicMaterial({ map: dashTexture, ...additive })
    const ring = new THREE.Mesh(planeGeometry, ringMaterial)
    ring.scale.setScalar(9.5)
    const dashRing = new THREE.Mesh(planeGeometry, dashMaterial)
    dashRing.scale.setScalar(11.5)
    const pulseMaterial = new THREE.MeshBasicMaterial({ map: ringTexture, ...additive })
    const pulse = new THREE.Mesh(planeGeometry, pulseMaterial)
    aura.add(halo, rays, ring, dashRing, pulse)

    // 스파크: 짧은 지그재그 빛 선
    const sparks = Array.from({ length: SPARK_COUNT }, () => {
      const geo = new THREE.BufferGeometry()
      geo.setAttribute('position', new THREE.BufferAttribute(new Float32Array(SPARK_POINTS * 3), 3))
      const material = new THREE.LineBasicMaterial({
        color: 0xcfe8ff,
        transparent: true,
        opacity: 0,
        blending: THREE.AdditiveBlending,
        depthWrite: false,
      })
      const line = new THREE.Line(geo, material)
      line.frustumCulled = false
      group.add(line)
      return { line, material, from: -1, to: -1, until: 0, bend: 0.2, next: 0.6 + Math.random() * 1.2 }
    })

    // 빛 입자: 다 모이면 또렷해진다
    const particleCount = small ? 120 : 260
    const particlePositions = new Float32Array(particleCount * 3)
    const prand = mulberry32(7)
    for (let i = 0; i < particleCount; i++) {
      const r = 4.5 + prand() * 8
      const theta = prand() * Math.PI * 2
      const phi = Math.acos(prand() * 2 - 1)
      particlePositions[i * 3] = r * Math.sin(phi) * Math.cos(theta)
      particlePositions[i * 3 + 1] = r * Math.sin(phi) * Math.sin(theta) * 0.7
      particlePositions[i * 3 + 2] = r * Math.cos(phi) - 2
    }
    const particleGeometry = new THREE.BufferGeometry()
    particleGeometry.setAttribute('position', new THREE.BufferAttribute(particlePositions, 3))
    const particleMaterial = new THREE.PointsMaterial({
      color: 0x9ec7ff,
      size: 0.06,
      map: glowTexture,
      transparent: true,
      opacity: 0.15,
      blending: THREE.AdditiveBlending,
      depthWrite: false,
    })
    const particles = new THREE.Points(particleGeometry, particleMaterial)
    scene.add(particles)

    const positions = pieces.map(() => new THREE.Vector3())
    const pos = new THREE.Vector3()
    const rot = new THREE.Quaternion()
    const spinQ = new THREE.Quaternion()
    const spinE = new THREE.Euler()
    const scl = new THREE.Vector3()
    const matrix = new THREE.Matrix4()
    const identity = new THREE.Quaternion()
    // 완성된 큐브는 위·앞·오른쪽 세 면이 보이는 각도로 기울인다
    const assembledTilt = new THREE.Quaternion().setFromEuler(new THREE.Euler(0.5, -0.65, 0))
    const outward = new THREE.Vector3()
    const dir = new THREE.Vector3()
    const perp = new THREE.Vector3()

    let spreadX = 1
    let narrow = false
    const resize = () => {
      if (!fitToHost(host, renderer, camera)) return
      // 세로 화면에서는 흩어지는 폭을 줄여 큐브가 화면 밖으로 나가지 않게 한다
      spreadX = Math.min(1, camera.aspect / 1.6)
      narrow = camera.aspect < 0.8
      camera.position.z = camera.aspect < 1 ? 22 : 16
      camera.updateProjectionMatrix()
    }

    // 영상의 번개 호: 떨어진 두 큐브 사이를 길게 휘어 잇고, 잠깐 지직거리다 사라진다
    const updateSpark = (spark: (typeof sparks)[number], t: number, strength: number) => {
      if (strength <= 0) {
        spark.material.opacity = 0
        return
      }
      if (t >= spark.next) {
        const from = Math.floor(Math.random() * pieces.length)
        let best = -1
        let bestDist = 8
        positions.forEach((p, j) => {
          if (j === from) return
          const dist = p.distanceTo(positions[from])
          if (dist < bestDist && dist > 2.5) {
            bestDist = dist
            best = j
          }
        })
        if (best >= 0) {
          spark.from = from
          spark.to = best
          spark.until = t + 0.35 + Math.random() * 0.35
          spark.bend = (Math.random() < 0.5 ? -1 : 1) * (0.12 + Math.random() * 0.14)
        }
        spark.next = t + 0.6 + Math.random() * 1.4
      }
      if (t > spark.until || spark.from < 0) {
        spark.material.opacity = 0
        return
      }
      dir.subVectors(positions[spark.to], positions[spark.from])
      const len = dir.length()
      dir.normalize()
      perp.set(-dir.y, dir.x, 0).normalize()
      // 큐브 중심이 아니라 겉면에서 시작하고 끝나게 반 칸씩 안쪽으로 당긴다
      const ax = positions[spark.from].x + dir.x * 0.5
      const ay = positions[spark.from].y + dir.y * 0.5
      const az = positions[spark.from].z + dir.z * 0.5
      const span = Math.max(len - 1, 0.1)
      const attr = spark.line.geometry.getAttribute('position') as THREE.BufferAttribute
      for (let k = 0; k < SPARK_POINTS; k++) {
        const f = k / (SPARK_POINTS - 1)
        const end = k === 0 || k === SPARK_POINTS - 1
        const curve = Math.sin(f * Math.PI) * span * spark.bend
        const jitter = end ? 0 : (Math.random() - 0.5) * 0.12
        attr.setXYZ(
          k,
          ax + dir.x * span * f + perp.x * (curve + jitter),
          ay + dir.y * span * f + perp.y * (curve + jitter),
          az + dir.z * span * f,
        )
      }
      attr.needsUpdate = true
      spark.material.opacity = strength * (0.5 + Math.random() * 0.5)
    }

    let shown = reducedMotion ? 1 : progress.current
    let last = 0
    const draw = (time: number) => {
      // 진행률은 HeroSection 에서 이미 속도 상한을 걸어 넘겨준다. 여기선 프레임 떨림만 다듬는다
      const target = reducedMotion ? 1 : progress.current
      // 프레임 수가 아니라 시간 기준으로 따라간다 (저사양 기기에서 늦게 모이지 않게)
      const dt = last ? Math.min((time - last) / 1000, 0.25) : 0
      last = time
      shown += (target - shown) * (1 - Math.exp(-dt * 12))
      const a = clamp01((shown - ASSEMBLE_START) / (ASSEMBLE_END - ASSEMBLE_START))
      const ea = easeInOutCubic(a)
      const t = time / 1000

      let d = 0
      let g = 0
      pieces.forEach((piece, i) => {
        const local = easeInOutCubic(clamp01((a - piece.delay) / (1 - MAX_DELAY)))
        const loose = 1 - local
        if (narrow) pos.copy(piece.scatterPosNarrow)
        else pos.set(piece.scatterPos.x * spreadX, piece.scatterPos.y, piece.scatterPos.z)

        let scale = piece.scatterScale
        if (piece.homePos) {
          pos.lerp(piece.homePos, local)
          // 모이는 길에 화면 앞쪽으로 휘어 지나가며 글자를 가린다
          pos.z += Math.sin(local * Math.PI) * 3.2
          scale = piece.scatterScale + (1 - piece.scatterScale) * local
        } else {
          // 배경 큐브는 바깥으로 빠지며 작아진다
          outward.copy(pos).setZ(0).normalize()
          pos.addScaledVector(outward, local * 9)
          scale *= 1 - local
        }
        if (!reducedMotion) pos.y += Math.sin(t * 0.8 + piece.phase) * 0.18 * loose

        // 회전은 쌓이지 않게 한다: 떠 있을 땐 제자리에서 살짝 흔들리고(누적 0바퀴),
        // 모이는 동안 정확히 1바퀴 돈 뒤 제자리에 멈춘다
        rot.copy(piece.scatterRot)
        if (!reducedMotion) {
          const sway = Math.sin(t * 0.5 + piece.phase) * 1.2 * loose
          spinE.set(piece.spin.x * sway, piece.spin.y * sway, piece.spin.z * sway)
          rot.multiply(spinQ.setFromEuler(spinE))
        }
        // 모일 때는 한 바퀴씩 돌지 않고, 지금 각도에서 제자리 각도로 가장 짧게 돌아 들어간다
        rot.slerp(identity, local)
        positions[i].copy(pos)

        const s = Math.max(scale, 0.0001)
        if (piece.glow) {
          const holder = glowObjects[g++]
          holder.position.copy(pos)
          holder.quaternion.copy(rot)
          holder.scale.setScalar(s)
          holder.visible = scale > 0.01
        } else {
          matrix.compose(pos, rot, scl.setScalar(s))
          darkMesh.setMatrixAt(d++, matrix)
        }
      })
      darkMesh.instanceMatrix.needsUpdate = true

      darkMaterial.color.copy(darkColor).lerp(assembledColor, ea)
      group.quaternion.copy(identity).slerp(assembledTilt, ea)
      // 전체 큐브는 모이는 동안 1바퀴만 돌고, 완성 뒤엔 좌우로 살짝 흔들리기만 한다
      // 완성된 큐브는 돌지 않고 좌우로 살짝 흔들리기만 한다
      group.rotateY(reducedMotion ? 0 : Math.sin(t * 0.35) * 0.18 * ea)
      // 다 모인 큐브가 아래 문구와 겹치지 않게 조금 올린다
      group.position.y = 0.55 * ea

      glowSpriteMaterial.opacity =
        0.55 + 0.35 * ea + (reducedMotion ? 0 : Math.sin(t * 2) * 0.08)
      particleMaterial.opacity = 0.12 + 0.6 * ea

      // 뒤쪽 효과는 거의 다 모였을 때(85%~) 켜진다
      const done = clamp01((ea - 0.85) / 0.15)
      aura.position.y = group.position.y
      haloMaterial.opacity = 0.55 * done
      raysMaterial.opacity = 0.5 * done
      ringMaterial.opacity = 0.55 * done
      dashMaterial.opacity = 0.35 * done
      if (!reducedMotion) {
        rays.rotation.z = t * 0.04
        ring.rotation.z = -t * 0.06
        dashRing.rotation.z = t * 0.09
        // 3초마다 고리 하나가 큐브에서 바깥으로 퍼지며 사라진다
        const wave = (t % 3) / 3
        pulse.scale.setScalar(5 + wave * 12)
        pulseMaterial.opacity = 0.5 * done * (1 - wave) ** 2
      }
      if (!reducedMotion) particles.rotation.y = t * 0.02

      const sparkStrength = reducedMotion ? 0 : clamp01(1 - a * 4)
      sparks.forEach((spark) => updateSpark(spark, t, sparkStrength))

      renderer.render(scene, camera)
    }

    resize()
    draw(0)
    onReady()

    const stopLoop = runWhileVisible(host, draw, !reducedMotion)
    const ro = new ResizeObserver(() => {
      resize()
      if (reducedMotion) draw(0)
    })
    ro.observe(host)

    return () => {
      stopLoop()
      ro.disconnect()
      geometry.dispose()
      coreGeometry.dispose()
      darkMaterial.dispose()
      brushed.dispose()
      planeGeometry.dispose()
      ;[haloMaterial, raysMaterial, ringMaterial, dashMaterial, pulseMaterial].forEach((m) => m.dispose())
      ;[raysTexture, ringTexture, dashTexture].forEach((tex) => tex.dispose())
      glassMaterial.dispose()
      coreMaterial.dispose()
      glowSpriteMaterial.dispose()
      glowTexture.dispose()
      darkMesh.dispose()
      sparks.forEach((s) => {
        s.line.geometry.dispose()
        s.material.dispose()
      })
      particleGeometry.dispose()
      particleMaterial.dispose()
      env.dispose()
      renderer.dispose()
      renderer.domElement.remove()
    }
  }, [progress, reducedMotion, onReady, onFail])

  return <div ref={hostRef} aria-hidden className="absolute inset-0" />
}

export default CubeAssembly
