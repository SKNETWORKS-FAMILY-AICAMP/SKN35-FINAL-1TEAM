import Reveal from './Reveal'

// auto: 사람이 아니라 HEADY가 처리하는 단계
const STEPS = [
  {
    title: '제출',
    actor: '작성자',
    auto: false,
    body: '새 버전을 올리면 개인정보를 가리고 기준 버전과 비교합니다.',
  },
  {
    title: '영향 팀 판정',
    actor: 'AI 제안',
    auto: true,
    body: '바뀐 내용을 보고 영향받는 팀을 제안합니다. 제출자가 빼거나 더할 수 있습니다.',
  },
  {
    title: '승인',
    actor: '승인권자',
    auto: false,
    body: '변경 비교를 나란히 보고 승인합니다.',
  },
  {
    title: 'HEAD 갱신',
    actor: '자동',
    auto: true,
    body: '승인과 동시에 새 버전이 팀이 참조할 기준 문서가 됩니다.',
  },
  {
    title: '3줄 알림',
    actor: '자동',
    auto: true,
    body: '영향받는 팀에 바뀐 내용을 세 줄로 정리해 보냅니다.',
  },
  {
    title: '팀 확인',
    actor: '영향 팀',
    auto: false,
    body: '작업 필요·불필요로 응답합니다. 2일 동안 응답이 없으면 한 번 더 알립니다.',
  },
]

function FlowSection() {
  return (
    <section id="flow" className="border-t border-foreground-50/[0.06] py-20 md:py-28">
      <div className="mx-auto w-full max-w-[1280px] px-5 md:px-10">
        <div className="grid gap-6 lg:grid-cols-12 lg:gap-8">
          <span className="landing-kicker lg:col-span-4">How it works</span>
          <Reveal className="lg:col-span-8">
            <h2 className="break-keep text-[clamp(1.9rem,3.8vw,3.1rem)] font-light leading-[1.14] tracking-[-0.04em] text-foreground-50">
              제출부터 확인까지, <span className="text-foreground-400">여섯 단계</span>
            </h2>
            <p className="mt-5 max-w-lg break-keep text-[15px] leading-[1.85] text-foreground-400">
              사람이 하는 일은 제출, 승인, 응답 세 가지입니다. 나머지는 HEADY가 처리합니다.
            </p>
          </Reveal>
        </div>

        <div className="mt-14 grid gap-x-6 sm:grid-cols-2 md:mt-20 lg:grid-cols-6">
          {STEPS.map((step, i) => (
            <Reveal key={step.title} delay={i * 60}>
              <div className="flex h-full flex-col border-t border-foreground-50/10 py-7">
                <div className="flex items-center justify-between gap-3">
                  <span className="text-[12px] tabular-nums text-foreground-600">0{i + 1}</span>
                  <span
                    className={`text-[12px] ${step.auto ? 'text-primary-400' : 'text-foreground-500'}`}
                  >
                    {step.actor}
                  </span>
                </div>
                <h3 className="mt-4 break-keep text-[18px] font-normal tracking-[-0.02em] text-foreground-50">
                  {step.title}
                </h3>
                <p className="mt-3 break-keep text-[14px] leading-[1.8] text-foreground-400">
                  {step.body}
                </p>
              </div>
            </Reveal>
          ))}
        </div>
      </div>
    </section>
  )
}

export default FlowSection
