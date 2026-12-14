import { lazy, Suspense } from 'react'

import Reveal from './Reveal'
import { usePrefersReducedMotion } from './hero/usePrefersReducedMotion'

// 첫 화면과 같은 three.js 청크를 다시 쓴다 (추가 다운로드는 이 파일 하나)
const ShatterCube = lazy(() => import('./hero/ShatterCube'))

function PlatformSection() {
  const reducedMotion = usePrefersReducedMotion()

  return (
    <section
      id="platform"
      className="relative overflow-hidden border-t border-foreground-50/[0.06] pt-20 pb-16 md:pt-28 md:pb-24"
    >
      {/* 부서진 큐브 뒤의 푸른 연기 */}
      <div aria-hidden className="platform-smoke pointer-events-none absolute" />

      {/* 큐브: 모바일에서는 제목 아래, 넓은 화면에서는 오른쪽에 깔린다 */}
      <div className="pointer-events-none absolute inset-x-0 top-[225px] h-[340px] md:inset-x-auto md:top-[8%] md:right-0 md:h-[84%] md:w-[64%]">
        <Suspense fallback={null}>
          <ShatterCube reducedMotion={reducedMotion} />
        </Suspense>
      </div>

      <div className="relative z-10 mx-auto w-full max-w-[1280px] px-5 md:px-10">
        <div className="grid gap-8 md:grid-cols-12 md:gap-8">
          <div className="flex flex-col justify-between gap-10 md:col-span-4 lg:col-span-3 md:min-h-[460px] md:pt-24">
            <span className="landing-kicker">Platform</span>
            <Reveal className="hidden md:block">
              <PlatformCopy />
            </Reveal>
          </div>

          <Reveal className="md:col-span-8 lg:col-span-9">
            <h2 className="text-[clamp(2.6rem,6.4vw,5.6rem)] font-light leading-[1.02] tracking-[-0.045em] text-foreground-50">
              하나의 기준,
              <br />
              하나의 흐름.
            </h2>
          </Reveal>
        </div>
      </div>

      <div className="relative z-10 mx-auto w-full max-w-[1280px] px-5 md:hidden">
        <div className="h-[350px]" aria-hidden />
        <PlatformCopy />
      </div>

      <Reveal
        delay={80}
        className="relative z-10 mx-auto mt-16 w-full max-w-[1280px] px-5 md:mt-28 md:px-10"
      >
        <blockquote className="max-w-[760px] text-[clamp(1.6rem,3.2vw,2.6rem)] font-light leading-[1.25] tracking-[-0.035em] text-foreground-50 md:ml-[25%]">
          “결정은 한 곳에 쌓이고,
          <br />
          <span className="text-foreground-500">확인은 각자의 자리에서.”</span>
        </blockquote>
      </Reveal>
    </section>
  )
}

function PlatformCopy() {
  return (
    <div className="max-w-xs">
      <p className="text-[15px] leading-[1.75] text-foreground-200">
        흩어진 결정을 한 곳에 모읍니다.
      </p>
      <p className="mt-3 text-[13px] leading-[1.8] text-foreground-500">
        승인된 산출물만 기준이 되고, 누가 확인했는지도 같은 화면에 남습니다.
      </p>
      <a
        href="#capabilities"
        className="mt-6 inline-flex items-center gap-1.5 rounded-md border border-foreground-50/15 px-3.5 py-2 text-[13px] text-foreground-200 transition-colors hover:border-foreground-50/30 hover:text-foreground-50"
      >
        기능 살펴보기
        <i className="ri-arrow-right-up-line" aria-hidden />
      </a>
    </div>
  )
}

export default PlatformSection
