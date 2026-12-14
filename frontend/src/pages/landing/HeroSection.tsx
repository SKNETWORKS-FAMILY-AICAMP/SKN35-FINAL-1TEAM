import { lazy, Suspense, useCallback, useEffect, useRef, useState } from 'react'
import { Link } from 'react-router'

import heroImage from '../../assets/images/hero.jpg'
import CtaButtons from './CtaButtons'
import { usePrefersReducedMotion } from './hero/usePrefersReducedMotion'

// three.js 는 첫 화면에서만 쓰여 따로 불러온다 (앱 화면 번들에는 들어가지 않는다)
const CubeAssembly = lazy(() => import('./hero/CubeAssembly'))

const KEYWORDS = ['기준 문서 HEAD', '3줄 변경 요약', '팀 확인 추적']

// 첫 화면은 화면 높이보다 길게 두고 안쪽 무대를 고정(sticky)한다.
// 이 구간을 스크롤하는 동안 진행률 0→1 에 맞춰 큐브가 모이고 문구가 바뀐다.
function HeroSection() {
  const reducedMotion = usePrefersReducedMotion()
  const trackRef = useRef<HTMLElement>(null)
  const stageRef = useRef<HTMLDivElement>(null)
  const progress = useRef(0)
  const [sceneReady, setSceneReady] = useState(false)
  const [sceneFailed, setSceneFailed] = useState(false)
  const onReady = useCallback(() => setSceneReady(true), [])
  const onFail = useCallback(() => setSceneFailed(true), [])

  useEffect(() => {
    if (reducedMotion) return
    const track = trackRef.current
    const stage = stageRef.current
    if (!track || !stage) return

    let frame = 0
    const update = () => {
      frame = 0
      const rect = track.getBoundingClientRect()
      const scrollable = rect.height - window.innerHeight
      const p = scrollable > 0 ? Math.min(1, Math.max(0, -rect.top / scrollable)) : 0
      progress.current = p
      // 문구 전환은 CSS 변수로만 바꿔 스크롤마다 리렌더하지 않는다
      stage.style.setProperty('--p', p.toFixed(4))
      stage.dataset.phase = p < 0.3 ? 'intro' : p > 0.7 ? 'done' : 'moving'
    }
    const onScroll = () => {
      if (!frame) frame = requestAnimationFrame(update)
    }
    update()
    window.addEventListener('scroll', onScroll, { passive: true })
    window.addEventListener('resize', onScroll)
    return () => {
      cancelAnimationFrame(frame)
      window.removeEventListener('scroll', onScroll)
      window.removeEventListener('resize', onScroll)
    }
  }, [reducedMotion])

  return (
    <section
      ref={trackRef}
      aria-label="확정은 여기서, 전달은 자동으로"
      className={`relative w-full ${reducedMotion ? '' : 'h-[230vh]'}`}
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
              to="/login"
              className="hero-outro-cta mt-7 inline-flex h-11 cursor-pointer items-center whitespace-nowrap rounded-[3px] bg-foreground-50 px-6 text-[14px] font-medium text-background-950 transition hover:bg-foreground-100"
            >
              로그인하고 시작하기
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
