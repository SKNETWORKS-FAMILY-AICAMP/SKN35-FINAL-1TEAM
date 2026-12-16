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
          <span className="landing-label lg:col-span-4">작동 방식</span>
          <Reveal className="lg:col-span-8">
            <h2 className="landing-h2">
              제출부터 확인까지, <span className="text-foreground-400">여섯 단계</span>
            </h2>
            <p className="landing-lead mt-5 max-w-lg">
              사람이 하는 일은 제출, 승인, 응답 세 가지입니다. 나머지는 HEADY가 처리합니다.
            </p>
          </Reveal>
        </div>

        {/* 문제·원칙의 열린 글 카드와 구분되도록 흐름은 패널 안의 연결된 타임라인으로 보여 준다 */}
        <div className="mt-14 rounded-2xl border border-foreground-50/10 bg-foreground-50/[0.02] p-6 md:mt-20 md:p-10">
          <div className="landing-meta flex flex-wrap items-center gap-x-6 gap-y-2">
            <span className="flex items-center gap-2">
              <span className="h-2.5 w-2.5 rounded-full bg-primary-400" aria-hidden />
              HEADY가 처리
            </span>
            <span className="flex items-center gap-2">
              <span
                className="h-2.5 w-2.5 rounded-full border border-foreground-50/40"
                aria-hidden
              />
              사람이 처리
            </span>
          </div>

          <ol className="mt-8 grid xl:mt-10 xl:grid-cols-6 xl:gap-6">
            {STEPS.map((step, i) => {
              const next = STEPS[i + 1]
              return (
                <li key={step.title} className="relative pb-9 last:pb-0 xl:pb-0">
                  {/* 다음 단계로 잇는 선: 모바일은 세로, 넓은 화면은 가로. 자동→자동 구간은 파란색 */}
                  {next && (
                    <span
                      aria-hidden
                      className={`absolute bottom-1 left-[13.5px] top-9 w-px xl:-right-4 xl:bottom-auto xl:left-9 xl:top-[13.5px] xl:h-px xl:w-auto ${
                        step.auto && next.auto ? 'bg-primary-400/50' : 'bg-foreground-50/15'
                      }`}
                    />
                  )}
                  <Reveal delay={i * 60} className="flex gap-5 xl:flex-col xl:gap-0">
                    <span
                      className={`flex h-7 w-7 shrink-0 items-center justify-center rounded-full text-[12px] tabular-nums ${
                        step.auto
                          ? 'bg-primary-400 font-medium text-background-950'
                          : 'border border-foreground-50/30 text-foreground-300'
                      }`}
                    >
                      {i + 1}
                    </span>
                    <div className="min-w-0 flex-1 xl:mt-5">
                      <span
                        className={`landing-meta inline-flex rounded-full border px-2.5 ${
                          step.auto
                            ? 'border-primary-400/30 text-primary-400'
                            : 'border-foreground-50/15'
                        }`}
                      >
                        {step.actor}
                      </span>
                      <h3 className="landing-h3 mt-3">{step.title}</h3>
                      <p className="landing-body mt-2">{step.body}</p>
                    </div>
                  </Reveal>
                </li>
              )
            })}
          </ol>
        </div>
      </div>
    </section>
  )
}

export default FlowSection
