import { useEffect, useRef } from 'react'
import * as THREE from 'three'

import {
  clamp01,
  createBrushedTexture,
  createStudioEnvironment,
  createGlowTexture,
  createRenderer,
  easeOutCubic,
  fitToHost,
  isSmallScreen,
  mulberry32,
  runWhileVisible,
} from './threeKit'

// 플랫폼 섹션: 큰 금속 큐브의 오른쪽이 작은 큐브로 부서져 흩어진다.
// 첫 화면(흩어진 큐브 → 하나로)과 반대 방향의 장면으로, 섹션이 지나가는 동안 조각이 더 벌어진다.

interface ShatterCubeProps {
  reducedMotion: boolean
  onFail?: () => void
}

const SIDE = 3 // 큰 큐브 한 변
const N = 8 // 한 변을 나눈 칸 수
const VOXEL = SIDE / N
const SOLID_COLS = 5 // 왼쪽에서 이만큼은 통짜, 나머지 열이 부서진다

interface Shard {
  home: THREE.Vector3
  drift: THREE.Vector3 // 완전히 벌어졌을 때 더해지는 이동량
  rot: THREE.Euler
  scale: number
  phase: number
}

function buildShards(extra: number): Shard[] {
  const rand = mulberry32(31)
  const half = SIDE / 2
  const shards: Shard[] = []

  for (let x = SOLID_COLS; x < N; x++) {
    // 오른쪽 열로 갈수록 더 많이, 더 멀리 떨어져 나간다
    const looseness = (x - SOLID_COLS + 1) / (N - SOLID_COLS)
    for (let y = 0; y < N; y++) {
      for (let z = 0; z < N; z++) {
        // 안쪽 칸은 보이지 않으므로 겉면 칸만 만든다
        const surface = x === N - 1 || y === 0 || y === N - 1 || z === 0 || z === N - 1
        if (!surface && x !== SOLID_COLS) continue
        // 오른쪽 열일수록 빈 칸이 많아 부서진 단면처럼 보이게 한다
        if (rand() < 0.15 + looseness * 0.55) continue
        const home = new THREE.Vector3(
          -half + (x + 0.5) * VOXEL,
          -half + (y + 0.5) * VOXEL,
          -half + (z + 0.5) * VOXEL,
        )
        const travel = looseness * looseness * (0.3 + rand() * 1.4)
        shards.push({
          home,
          drift: new THREE.Vector3(
            travel * (1.4 + rand()),
            travel * (rand() - 0.35) * 1.2,
            travel * (rand() - 0.5) * 1.2,
          ),
          rot: new THREE.Euler(
            (rand() - 0.5) * travel,
            (rand() - 0.5) * travel,
            (rand() - 0.5) * travel,
          ),
          scale: 0.92 - looseness * rand() * 0.3,
          phase: rand() * Math.PI * 2,
        })
      }
    }
  }
  // 이미 떨어져 나가 오른쪽 공간에 떠 있는 작은 조각
  for (let i = 0; i < extra; i++) {
    shards.push({
      home: new THREE.Vector3(half + 0.3 + rand() * 0.6, -half + rand() * SIDE, -half + rand() * SIDE),
      drift: new THREE.Vector3(1.2 + rand() * 3.2, (rand() - 0.4) * 2.4, (rand() - 0.5) * 2),
      rot: new THREE.Euler(rand() * 3, rand() * 3, rand() * 3),
      scale: 0.25 + rand() * 0.55,
      phase: rand() * Math.PI * 2,
    })
  }
  return shards
}

function ShatterCube({ reducedMotion, onFail }: ShatterCubeProps) {
  const hostRef = useRef<HTMLDivElement>(null)

  useEffect(() => {
    const host = hostRef.current
    if (!host) return

    const small = isSmallScreen()
    const renderer = createRenderer(host, small)
    if (!renderer) {
      onFail?.()
      return
    }

    const scene = new THREE.Scene()
    const env = createStudioEnvironment(renderer)
    scene.environment = env.texture

    const camera = new THREE.PerspectiveCamera(32, 1, 0.1, 100)
    camera.position.set(0, 0.4, 12)

    // 차가운 윗빛 + 뒤쪽 푸른 역광 (부서진 면 틈으로 새어 나온다)
    const key = new THREE.DirectionalLight(0xe6eeff, 0.9)
    key.position.set(-4, 6, 6)
    const back = new THREE.PointLight(0x3b82f6, 22, 12, 1.6)
    back.position.set(3.2, 0.4, -2.2)
    const fill = new THREE.DirectionalLight(0x2563eb, 0.1)
    fill.position.set(6, -2, 3)
    scene.add(key, back, fill, new THREE.AmbientLight(0x4b6a9b, 0.25))

    const group = new THREE.Group()
    // 왼쪽 앞 모서리가 보이도록 돌리고, 오른쪽 아래에 둔다
    group.rotation.set(0.22, -0.62, 0)
    scene.add(group)

    // 헤어라인 금속: 통짜 면에 결이 보이도록 거칠기 지도를 쓴다
    const brushed = createBrushedTexture(23)
    const metal = new THREE.MeshPhysicalMaterial({
      color: 0x515b6d,
      metalness: 1,
      roughness: 0.55,
      roughnessMap: brushed,
      bumpMap: brushed,
      bumpScale: 0.06,
      clearcoat: 0.8,
      clearcoatRoughness: 0.15,
      envMapIntensity: 0.5,
    })

    // 통짜 부분
    const solidWidth = SOLID_COLS * VOXEL
    const solidGeometry = new THREE.BoxGeometry(solidWidth, SIDE, SIDE)
    const solid = new THREE.Mesh(solidGeometry, metal)
    solid.position.x = -SIDE / 2 + solidWidth / 2
    group.add(solid)

    // 모서리 빛: 통짜 부분의 테두리를 시안으로 빛나게 한다
    const edgeGeometry = new THREE.EdgesGeometry(solidGeometry)
    // 선(1px)만으로는 빛이 안 보여서, 모서리마다 가는 막대를 세워 빛나게 한다
    const barGeometry = new THREE.BoxGeometry(1, 1, 1)
    const barMaterial = new THREE.MeshBasicMaterial({
      color: 0x7dd3fc,
      transparent: true,
      opacity: 0.9,
      blending: THREE.AdditiveBlending,
      depthWrite: false,
    })
    const edgePos = edgeGeometry.getAttribute('position')
    const a = new THREE.Vector3()
    const b = new THREE.Vector3()
    for (let i = 0; i < edgePos.count; i += 2) {
      a.fromBufferAttribute(edgePos, i)
      b.fromBufferAttribute(edgePos, i + 1)
      const bar = new THREE.Mesh(barGeometry, barMaterial)
      bar.position.addVectors(a, b).multiplyScalar(0.5).add(solid.position)
      const len = a.distanceTo(b)
      const thick = 0.028
      bar.scale.set(
        Math.abs(b.x - a.x) > 0.01 ? len : thick,
        Math.abs(b.y - a.y) > 0.01 ? len : thick,
        Math.abs(b.z - a.z) > 0.01 ? len : thick,
      )
      group.add(bar)
    }

    // 부서진 조각
    const shards = buildShards(small ? 12 : 22)
    const shardGeometry = new THREE.BoxGeometry(VOXEL, VOXEL, VOXEL)
    const shardMesh = new THREE.InstancedMesh(shardGeometry, metal, shards.length)
    group.add(shardMesh)

    // 부서진 틈의 푸른 빛 번짐
    const glowTexture = createGlowTexture('90, 150, 255')
    const glowMaterial = new THREE.SpriteMaterial({
      map: glowTexture,
      color: 0x3b82f6,
      transparent: true,
      opacity: 0.55,
      blending: THREE.AdditiveBlending,
      depthWrite: false,
    })
    const glows = [
      { x: SIDE / 2 + 0.4, y: 0.6, z: -0.6, s: 5.5 },
      { x: SIDE / 2 + 1.8, y: -0.4, z: -1, s: 4 },
      { x: SIDE / 2 - 0.3, y: -1, z: 0.4, s: 3 },
    ].map(({ x, y, z, s }) => {
      const sprite = new THREE.Sprite(glowMaterial)
      sprite.position.set(x, y, z)
      sprite.scale.setScalar(s)
      group.add(sprite)
      return sprite
    })

    const pos = new THREE.Vector3()
    const rot = new THREE.Quaternion()
    const euler = new THREE.Euler()
    const scl = new THREE.Vector3()
    const matrix = new THREE.Matrix4()

    const resize = () => {
      if (!fitToHost(host, renderer, camera)) return
      // 좁은 화면에서는 뒤로 물러나 조각이 잘리지 않게 한다
      camera.position.z = camera.aspect < 1 ? 15 : 12
      group.position.set(camera.aspect < 1 ? -0.6 : -0.9, -0.3, 0)
      camera.updateProjectionMatrix()
    }

    const draw = (time: number) => {
      const t = time / 1000
      // 섹션이 화면 아래에서 들어와 위로 나갈 때까지 0 → 1
      const rect = host.getBoundingClientRect()
      const vh = window.innerHeight || 1
      const p = reducedMotion ? 0.5 : clamp01((vh - rect.top) / (vh + rect.height))
      const spread = 0.35 + easeOutCubic(p) * 0.9

      shards.forEach((shard, i) => {
        const bob = reducedMotion ? 0 : Math.sin(t * 0.9 + shard.phase) * 0.05
        pos.copy(shard.home).addScaledVector(shard.drift, spread)
        pos.y += bob * shard.drift.length()
        euler.set(
          shard.rot.x * spread + (reducedMotion ? 0 : bob),
          shard.rot.y * spread,
          shard.rot.z * spread,
        )
        rot.setFromEuler(euler)
        matrix.compose(pos, rot, scl.setScalar(shard.scale))
        shardMesh.setMatrixAt(i, matrix)
      })
      shardMesh.instanceMatrix.needsUpdate = true

      if (!reducedMotion) {
        group.rotation.y = -0.62 + Math.sin(t * 0.15) * 0.06
        barMaterial.opacity = 0.75 + Math.sin(t * 1.6) * 0.15
        glows[0].material.opacity = 0.45 + Math.sin(t * 0.7) * 0.1
      }

      renderer.render(scene, camera)
    }

    resize()
    draw(0)

    const stopLoop = runWhileVisible(host, draw, !reducedMotion)
    const ro = new ResizeObserver(() => {
      resize()
      if (reducedMotion) draw(0)
    })
    ro.observe(host)

    return () => {
      stopLoop()
      ro.disconnect()
      solidGeometry.dispose()
      edgeGeometry.dispose()
      barGeometry.dispose()
      barMaterial.dispose()
      shardGeometry.dispose()
      shardMesh.dispose()
      metal.dispose()
      brushed.dispose()
      glowMaterial.dispose()
      glowTexture.dispose()
      env.dispose()
      renderer.dispose()
      renderer.domElement.remove()
    }
  }, [reducedMotion, onFail])

  return <div ref={hostRef} aria-hidden className="absolute inset-0" />
}

export default ShatterCube
