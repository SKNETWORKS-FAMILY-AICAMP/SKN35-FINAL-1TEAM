import Reveal from './Reveal'

// 승인 흐름은 작동 흐름 섹션이 보여 주므로 여기서는 데이터를 다루는 규칙만 둔다
const PRINCIPLES = [
  {
    title: '개인정보는 가린 채로만 AI에 전달된다',
    body: 'AI 요약과 영향 팀 판정에는 개인정보를 가린 글만 들어갑니다.',
  },
  {
    title: '권한 밖은 보이지 않는다',
    body: '팀 내부 문서는 팀 안에서만, 외부 공유 문서는 정해진 범위에서만 열립니다.',
  },
  {
    title: '모든 판단에 근거가 남는다',
    body: '누가 언제 무엇을 승인했는지 감사 로그로 남아 나중에 되짚을 수 있습니다.',
  },
]

function PrinciplesSection() {
  return (
    <section
      id="principles"
      className="relative overflow-hidden border-t border-foreground-50/[0.06] py-20 md:py-28"
    >
      <div className="landing-glow pointer-events-none absolute inset-0" aria-hidden />
      <div className="relative mx-auto w-full max-w-[1280px] px-5 md:px-10">
        <div className="grid gap-6 lg:grid-cols-12 lg:gap-8">
          <span className="landing-label lg:col-span-4">원칙</span>
          <Reveal className="lg:col-span-8">
            <h2 className="text-[clamp(1.9rem,3.6vw,2.9rem)] font-light leading-[1.16] tracking-[-0.04em] text-foreground-50">
              믿고 맡길 수 있는 세 가지 원칙
            </h2>
            <p className="mt-5 max-w-lg text-[15px] leading-[1.85] text-foreground-400">
              기능이 아니라 규칙입니다. 어떤 문서를 올려도 똑같이 적용됩니다.
            </p>
          </Reveal>
        </div>

        <div className="mt-16 grid gap-x-12 md:mt-24 md:grid-cols-3">
          {PRINCIPLES.map((item, i) => (
            <Reveal key={item.title} delay={i * 80}>
              <div className="flex flex-col gap-3 border-t border-foreground-50/10 py-8 md:py-10">
                <div className="flex items-baseline justify-between gap-4">
                  <h3 className="text-[19px] font-normal tracking-[-0.02em] text-foreground-50">
                    {item.title}
                  </h3>
                  <span className="text-[12px] tabular-nums text-foreground-600">0{i + 1}</span>
                </div>
                <p className="max-w-md text-[14.5px] leading-[1.85] text-foreground-400">
                  {item.body}
                </p>
              </div>
            </Reveal>
          ))}
        </div>
      </div>
    </section>
  )
}

export default PrinciplesSection
