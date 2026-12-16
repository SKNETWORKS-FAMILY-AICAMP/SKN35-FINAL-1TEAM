import { lazy, Suspense, useCallback, useEffect, useRef, useState } from 'react'
import { Link } from 'react-router'

import heroImage from '../../assets/images/hero.jpg'
import { hasSession } from '../../hooks/useAuth'
import CtaButtons from './CtaButtons'
import { usePrefersReducedMotion } from './hero/usePrefersReducedMotion'

// three.js 는 첫 화면에서만 쓰여 따로 불러온다 (앱 화면 번들에는 들어가지 않는다)
const CubeAssembly = lazy(() => import('./hero/CubeAssembly'))

const KEYWORDS = ['기준 문서 HEAD', '3줄 변경 요약', '팀 확인 추적']

// 진행률 기준점 (CubeAssembly 의 ASSEMBLE_END, index.css 의 .hero-outro 와 맞춘다)
const COMPLETE_AT = 0.86 // 큐브가 다 모이는 지점
// 완성 문구가 다 나타나는 지점 (index.css .hero-outro: (p - 0.8) × 12 = 1)
const TEXT_SHOWN_AT = 0.8 + 1 / 12
const GATE_AT = 0.9 // 완성 장면에서 스크롤을 잠깐 붙잡는 지점 (풀리면 0.4화면 안에 다음 섹션)
// 첫 문구가 다 사라지는 지점 (index.css .hero-intro: 0.32 ~ 0.66, 큐브가 한창 모이는 동안)
const INTRO_OUT_AT = 0.66

// 첫 화면은 화면 높이보다 길게 두고 안쪽 무대를 고정(sticky)한다.
// 이 구간을 스크롤하는 동안 진행률 0→1 에 맞춰 큐브가 모이고 문구가 바뀐다.
function HeroSection() {
  const reducedMotion = usePrefersReducedMotion()
  const trackRef = useRef<HTMLElement>(null)
  const stageRef = useRef<HTMLDivElement>(null)
  const progress = useRef(0)
  const [sceneReady, setSceneReady] = useState(false)
  const signedIn = hasSession()
  const [sceneFailed, setSceneFailed] = useState(false)
  const onReady = useCallback(() => setSceneReady(true), [])
  const onFail = useCallback(() => setSceneFailed(true), [])

  useEffect(() => {
    if (reducedMotion) return
    const track = trackRef.current
    const stage = stageRef.current
    if (!track || !stage) return

    // 스크롤 위치(target)를 바로 쓰지 않고, 화면에 보이는 진행률(shown)이 따라가게 한다.
    //  - 부드럽게: 남은 거리에 비례해 다가간다
    //  - 속도 상한: 스크롤을 한 번에 확 내려도 초당 MAX_SPEED 이상은 진행하지 않는다
    // 큐브와 문구가 같은 값을 쓰므로 둘의 진행이 어긋나지 않는다
    const MAX_SPEED = 0.2 // 전체(0→1)를 최소 5초에 걸쳐 재생
    const readTarget = () => {
      const rect = track.getBoundingClientRect()
      const scrollable = rect.height - window.innerHeight
      return scrollable > 0 ? Math.min(1, Math.max(0, -rect.top / scrollable)) : 0
    }
    const apply = (p: number) => {
      progress.current = p
      // 문구 전환은 CSS 변수로만 바꿔 스크롤마다 리렌더하지 않는다
      stage.style.setProperty('--p', p.toFixed(4))
      stage.dataset.phase = p < INTRO_OUT_AT ? 'intro' : p >= COMPLETE_AT ? 'done' : 'moving'
    }

    // 완성 지점 멈춤: GATE 위치에서 아래로 가는 스크롤을 붙잡고,
    // 큐브가 다 모이고 완성 문구가 다 나타난 뒤 HOLD_MS 가 지나면 풀어 준다.
    //  - 한 번 지나가면 풀리고, 히어로 앞부분(p < 0.4)으로 돌아가면 다시 걸린다
    //  - 위로 올리는 스크롤은 막지 않는다
    //  - 스크롤 입력과 상관없이 시간으로만 푼다 (트랙패드 관성이 이어져도 1초 뒤엔 풀린다)
    const HOLD_MS = 1000
    //  - 메뉴 링크(#capabilities 등)·뒤로 가기·End 키처럼 한 번에 크게 이동하면 걸지 않는다
    let gateArmed = readTarget() < GATE_AT
    let lastY = window.scrollY
    let navUntil = 0 // 메뉴 링크로 이동하는 동안(부드러운 스크롤)은 걸지도, 다시 걸지도 않는다
    let textShownAt = 0 // 완성 문구가 다 나타난 시각
    const gateY = () => {
      const rect = track.getBoundingClientRect()
      return window.scrollY + rect.top + (rect.height - window.innerHeight) * GATE_AT
    }
    const holding = () => {
      if (!gateArmed || performance.now() < navUntil) return false
      const now = performance.now()
      const ready = textShownAt > 0 && now - textShownAt >= HOLD_MS
      if (ready) {
        gateArmed = false
        return false
      }
      return true
    }
    const atGate = () => window.scrollY >= gateY() - 2

    let target = readTarget()
    let shown = target
    let frame = 0
    let last = 0
    const tick = (time: number) => {
      const dt = last ? Math.min((time - last) / 1000, 0.5) : 1 / 60
      last = time
      const step = (target - shown) * (1 - Math.exp(-dt * 8))
      const limit = MAX_SPEED * dt
      shown += Math.max(-limit, Math.min(limit, step))
      if (Math.abs(target - shown) < 0.0005) shown = target
      apply(shown)
      if (shown >= TEXT_SHOWN_AT && !textShownAt) textShownAt = performance.now()
      if (shown < TEXT_SHOWN_AT) textShownAt = 0
      if (shown !== target) frame = requestAnimationFrame(tick)
      else {
        frame = 0
        last = 0
      }
    }
    const onScroll = () => {
      const movingUp = window.scrollY < lastY
      const jump = Math.abs(window.scrollY - lastY)
      lastY = window.scrollY
      if (jump > window.innerHeight * 1.5) gateArmed = false
      // 키보드(스페이스·PageDown)·모바일 관성처럼 막을 수 없는 스크롤은 GATE 로 되돌린다
      if (holding()) {
        const y = gateY()
        if (window.scrollY > y + 1) {
          window.scrollTo(0, y)
          lastY = y
        }
      }
      target = readTarget()
      // 위로 올려 히어로 앞부분으로 돌아왔을 때만 다시 건다 (링크로 내려가는 중에는 걸지 않게)
      if (target < 0.4 && movingUp && performance.now() >= navUntil) {
        gateArmed = true
      }
      if (!frame) frame = requestAnimationFrame(tick)
    }
    // 휠·트랙패드: GATE 에 닿은 뒤 아래로 가는 입력은 아예 막아 화면이 튀지 않게 한다
    const onWheel = (e: WheelEvent) => {
      if (e.deltaY > 0 && atGate() && holding()) {
        e.preventDefault()
      }
    }
    let touchY = 0
    const onTouchStart = (e: TouchEvent) => {
      touchY = e.touches[0]?.clientY ?? 0
    }
    const onTouchMove = (e: TouchEvent) => {
      const y = e.touches[0]?.clientY ?? 0
      if (touchY - y > 0 && atGate() && holding()) {
        e.preventDefault()
      }
    }

    const onAnchorClick = (e: MouseEvent) => {
      const link = (e.target as Element | null)?.closest?.('a[href*="#"]')
      if (link) {
        gateArmed = false
        navUntil = performance.now() + 3000
      }
    }

    apply(shown)
    document.addEventListener('click', onAnchorClick, true)
    window.addEventListener('scroll', onScroll, { passive: true })
    window.addEventListener('resize', onScroll)
    window.addEventListener('wheel', onWheel, { passive: false })
    window.addEventListener('touchstart', onTouchStart, { passive: true })
    window.addEventListener('touchmove', onTouchMove, { passive: false })
    return () => {
      cancelAnimationFrame(frame)
      window.removeEventListener('scroll', onScroll)
      window.removeEventListener('resize', onScroll)
      document.removeEventListener('click', onAnchorClick, true)
      window.removeEventListener('wheel', onWheel)
      window.removeEventListener('touchstart', onTouchStart)
      window.removeEventListener('touchmove', onTouchMove)
    }
  }, [reducedMotion])

  return (
    <section
      ref={trackRef}
      aria-label="확정은 여기서, 전달은 자동으로"
      className={`relative w-full ${reducedMotion ? '' : 'h-[520vh]'}`}
    >
      <div
        ref={stageRef}
        data-phase="intro"
        className="hero-stage group/stage sticky top-0 isolate flex h-[100svh] min-h-[600px] w-full items-center overflow-hidden"
      >
        {/* WebGL 을 못 쓰는 환경에서만 기존 이미지를 보여 준다 */}
        {sceneFailed && (
          <img
            src={heroImage}
            alt=""
            aria-hidden
            className="absolute inset-0 -z-20 h-full w-full object-cover object-center"
          />
        )}
        {!sceneFailed && (
          <div
            className={`pointer-events-none absolute inset-0 -z-10 transition-opacity duration-1000 motion-reduce:transition-none ${sceneReady ? 'opacity-100' : 'opacity-0'}`}
          >
            <Suspense fallback={null}>
              <CubeAssembly
                progress={progress}
                completeAt={COMPLETE_AT}
                reducedMotion={reducedMotion}
                onReady={onReady}
                onFail={onFail}
              />
            </Suspense>
          </div>
        )}
        <div className="hero-vignette pointer-events-none absolute inset-0 -z-[5]" aria-hidden />

        {/* 1단계: 흩어진 큐브 위의 첫 문구 */}
        {/* 글자는 항상 큐브 위에 둔다 */}
        <div className="hero-intro relative z-20 mx-auto w-full max-w-[1280px] px-5 pt-16 md:px-10">
          <div className="flex w-full flex-col items-center text-center">
            <span className="landing-kicker animate-fade-up">THE COMPANY-WIDE BRAIN</span>
            <h1 className="mt-7 max-w-[900px] text-[clamp(2.5rem,6.2vw,5.1rem)] font-light leading-[1.06] tracking-[-0.045em] text-foreground-50">
              <span className="block animate-fade-up">확정은 여기서,</span>
              <span
                className="block animate-fade-up text-foreground-400"
                style={{ animationDelay: '120ms' }}
              >
                전달은 자동으로.
              </span>
            </h1>
            <p
              className="mt-7 max-w-[520px] animate-fade-up break-keep text-[16px] leading-[1.75] text-foreground-300 md:text-[17px]"
              style={{ animationDelay: '220ms' }}
            >
              승인된 문서만 기준이 되고, 바뀐 내용은 영향받는 팀에 세 줄로 도착합니다.
            </p>
            <div className="mt-10 animate-fade-up" style={{ animationDelay: '320ms' }}>
              <CtaButtons />
            </div>
            <div
              className="mt-14 hidden animate-fade-up flex-wrap items-center justify-center gap-x-6 sm:flex gap-y-2 text-[12.5px] uppercase tracking-[0.2em] text-foreground-500"
              style={{ animationDelay: '420ms' }}
            >
              {KEYWORDS.map((keyword, i) => (
                <span key={keyword} className="contents">
                  {i > 0 && <span className="h-1 w-1 rounded-full bg-foreground-600" aria-hidden />}
                  <span>{keyword}</span>
                </span>
              ))}
            </div>
          </div>
        </div>

        {/* 2단계: 큐브가 하나로 모인 뒤의 문구 (동작 줄이기에서는 쓰지 않는다) */}
        {!reducedMotion && (
          <div className="hero-outro pointer-events-none absolute inset-x-0 bottom-[12%] z-20 flex flex-col items-center px-5 text-center">
            <p className="break-keep text-[clamp(1.6rem,3.6vw,2.8rem)] font-light leading-[1.15] tracking-[-0.035em] text-foreground-50">
              흩어진 산출물이,
              <span className="text-foreground-400"> 하나의 기준으로.</span>
            </p>
            <Link
              to={signedIn ? '/dashboard' : '/login'}
              className="hero-outro-cta mt-7 inline-flex h-11 cursor-pointer items-center whitespace-nowrap rounded-[3px] bg-foreground-50 px-6 text-[14px] font-medium text-background-950 transition hover:bg-foreground-100"
            >
              {signedIn ? '대시보드로 이동' : '로그인하고 시작하기'}
            </Link>
          </div>
        )}

        {!reducedMotion && (
          <div
            className="hero-scroll-hint pointer-events-none absolute bottom-6 left-1/2 z-20 -translate-x-1/2 text-foreground-500"
            aria-hidden
          >
            <i className="ri-arrow-down-line animate-bounce text-lg motion-reduce:animate-none" />
          </div>
        )}
      </div>
    </section>
  )
}

export default HeroSection
