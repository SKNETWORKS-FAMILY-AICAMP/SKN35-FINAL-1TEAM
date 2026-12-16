import Reveal from './Reveal'

// 히어로 키워드(기준 문서 HEAD · 3줄 변경 요약 · 팀 확인 추적)와 한 줄씩 짝을 이룬다
const PROBLEMS = [
  {
    title: '최신본이 헷갈린다',
    body: '수정본이 메신저와 메일에 흩어져, 어떤 파일이 기준인지 사람마다 다르게 알고 있습니다.',
    answer: '기준 문서 HEAD',
  },
  {
    title: '변경이 늦게, 일부만 전달된다',
    body: '설계서가 바뀌어도 영향받는 팀은 마지막에, 그것도 말로 전해 듣습니다.',
    answer: '3줄 변경 요약',
  },
  {
    title: '누가 확인했는지 모른다',
    body: '알림은 보냈지만 읽었는지, 작업이 필요한지는 다시 물어봐야 압니다.',
    answer: '팀 확인 추적',
  },
]

function ProblemSection() {
  return (
    <section id="problem" className="border-t border-foreground-50/[0.06] py-20 md:py-28">
      <div className="mx-auto w-full max-w-[1280px] px-5 md:px-10">
        <div className="grid gap-6 lg:grid-cols-12 lg:gap-8">
          <span className="landing-kicker lg:col-span-4">Problem</span>
          <Reveal className="lg:col-span-8">
            <h2 className="break-keep text-[clamp(1.9rem,3.8vw,3.1rem)] font-light leading-[1.14] tracking-[-0.04em] text-foreground-50">
              “그거 최신본 맞아?”
            </h2>
            <p className="mt-5 max-w-lg break-keep text-[15px] leading-[1.85] text-foreground-400">
              프로젝트 문서가 바뀔 때마다 회의에서 반복되는 질문입니다. 원인은 세 가지입니다.
            </p>
          </Reveal>
        </div>

        <div className="mt-14 grid gap-x-10 md:mt-20 md:grid-cols-3">
          {PROBLEMS.map((item, i) => (
            <Reveal key={item.title} delay={i * 80}>
              <div className="flex h-full flex-col border-t border-foreground-50/10 py-8">
                <span className="text-[12px] tabular-nums text-foreground-600">0{i + 1}</span>
                <h3 className="mt-4 break-keep text-[19px] font-normal tracking-[-0.02em] text-foreground-50">
                  {item.title}
                </h3>
                <p className="mt-3 flex-1 break-keep text-[14.5px] leading-[1.85] text-foreground-400">
                  {item.body}
                </p>
                <p className="mt-6 flex items-center gap-2 text-[13px] text-primary-400">
                  <i className="ri-arrow-right-line" aria-hidden />
                  {item.answer}
                </p>
              </div>
            </Reveal>
          ))}
        </div>
      </div>
    </section>
  )
}

export default ProblemSection
