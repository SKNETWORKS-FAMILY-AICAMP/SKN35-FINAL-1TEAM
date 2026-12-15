import { useEffect, useRef, type RefObject } from 'react'

import { HeroScene, hasWebGL } from './HeroScene'

// 흩어진 큐브들이 스크롤에 따라 3×3×3 큐브 하나로 모이는 3D 장면(HeroScene)을 붙이는 얇은 껍데기.
// 스크롤 진행률·멈춤·문구 전환은 HeroSection 이 맡고, 여기서는 그 진행률을 장면의 시간표로 바꿔 넘긴다.

interface CubeAssemblyProps {
  progress: RefObject<number> // HeroSection 의 진행률 0~1. 매 프레임 읽는다 (리렌더 없이)
  completeAt: number // HeroSection 에서 큐브가 다 모이는 진행률
  reducedMotion: boolean // 동작 줄이기: 완성된 큐브를 정지 화면으로 보여 준다
  onReady: () => void // 장면을 만든 뒤 (캔버스를 서서히 드러낸다)
  onFail: () => void // WebGL 을 못 쓰거나 3번 다시 시도해도 실패 (대체 이미지를 보여 준다)
}

const MAX_RETRY = 3
const RETRY_MS = 300
// 장면 시간표(HeroScene TIMELINE)에서 다 모이고(0.68) 번쩍인(0.685) 바로 뒤
const SCENE_COMPLETE = 0.7
// 장면은 0.1 부터 큐브를 움직인다 (그 앞은 마우스 hover 구간).
// 우리 진행률의 첫 LEAD 만큼에서 그 빈 구간을 다 지나가게 해, 스크롤하자마자 큐브가 움직이게 한다
const SCENE_START = 0.1
const LEAD = 0.012 // 약 45px

function CubeAssembly({ progress, completeAt, reducedMotion, onReady, onFail }: CubeAssemblyProps) {
  const hostRef = useRef<HTMLDivElement>(null)

  useEffect(() => {
    const host = hostRef.current
    if (!host) return
    if (!hasWebGL()) {
      onFail()
      return
    }

    // 우리 진행률 completeAt 이 장면의 '완성 + 번쩍임' 지점에 오도록 늘려 맞춘다
    const toScene = (p: number) =>
      p <= LEAD
        ? (p / LEAD) * SCENE_START
        : p <= completeAt
          ? SCENE_START + ((p - LEAD) / (completeAt - LEAD)) * (SCENE_COMPLETE - SCENE_START)
          : SCENE_COMPLETE + ((p - completeAt) / (1 - completeAt)) * (1 - SCENE_COMPLETE)

    let scene: HeroScene | null = null
    let frame = 0
    let retryTimer = 0
    let tries = 0
    let disposed = false

    const feed = () => {
      frame = requestAnimationFrame(feed)
      scene?.setProgress(toScene(progress.current))
    }
    // 초기화 오류나 GPU 컨텍스트를 잃으면 잠깐 뒤 다시 만든다. 3번 실패하면 대체 이미지로 넘긴다
    const retry = () => {
      scene?.dispose()
      scene = null
      tries += 1
      if (tries > MAX_RETRY) {
        onFail()
        return
      }
      window.clearTimeout(retryTimer)
      retryTimer = window.setTimeout(mount, RETRY_MS)
    }
    const mount = () => {
      if (disposed) return
      try {
        scene = new HeroScene(host, { still: reducedMotion, onLost: retry })
        scene.setProgress(reducedMotion ? 1 : toScene(progress.current))
        onReady()
      } catch {
        retry()
      }
    }

    mount()
    if (!reducedMotion) frame = requestAnimationFrame(feed)
    return () => {
      disposed = true
      cancelAnimationFrame(frame)
      window.clearTimeout(retryTimer)
      scene?.dispose()
    }
  }, [progress, completeAt, reducedMotion, onReady, onFail])

  return <div ref={hostRef} className="h-full w-full" aria-hidden />
}

export default CubeAssembly
