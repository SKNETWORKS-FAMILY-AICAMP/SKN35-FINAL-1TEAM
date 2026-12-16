const FAQS = [
  {
    q: '기준 문서(HEAD)가 정확히 무엇인가요?',
    a: '팀이 공식적으로 참조해야 하는 단 하나의 버전입니다. 승인된 산출물만 HEAD가 될 수 있고, 같은 문서의 이전 버전은 기록으로만 남습니다.',
  },
  {
    q: '기존에 쓰던 문서 도구를 바꿔야 하나요?',
    a: '아닙니다. 지금 쓰는 문서를 그대로 올리고 버전만 관리합니다. 한글(HWP·HWPX), 워드, 파워포인트, 엑셀, PDF, 마크다운, 텍스트를 모두 다룹니다.',
  },
  {
    q: 'AI 요약이 틀리면 어떻게 되나요?',
    a: "요약은 승인된 변경만으로 만들고, 알림에서 '변경 보기'를 누르면 원문 비교를 바로 열 수 있습니다. 요약이 이상하면 원문으로 확인하면 됩니다.",
  },
  {
    q: '어떤 팀에 알림이 갈지는 누가 정하나요?',
    a: 'AI가 영향 팀을 먼저 제안하고, 제출자가 팀을 제외하거나 추가할 수 있습니다.',
  },
]

function FaqSection() {
  return (
    <section id="faq" className="border-t border-foreground-50/[0.06] py-20 md:py-28">
      <div className="mx-auto grid w-full max-w-[1280px] gap-10 px-5 md:px-10 lg:grid-cols-12 lg:gap-8">
        <span className="landing-label lg:col-span-4">자주 묻는 질문</span>

        <div className="lg:col-span-8">
          <h2 className="text-[clamp(1.6rem,2.6vw,2.2rem)] font-light leading-[1.2] tracking-[-0.03em] text-foreground-50">
            궁금한 것만 짧게
          </h2>
          <div className="mt-10 border-t border-foreground-50/10 md:mt-14">
            {FAQS.map((item) => (
              <details key={item.q} className="group border-b border-foreground-50/10">
                <summary className="flex cursor-pointer list-none items-center gap-6 py-6 md:py-7">
                  <span className="flex-1 text-[16px] leading-snug text-foreground-200 transition-colors group-hover:text-foreground-50 md:text-[17px]">
                    {item.q}
                  </span>
                  <span className="flex h-6 w-6 shrink-0 items-center justify-center text-foreground-500 transition-transform duration-300 group-open:rotate-45">
                    <i className="ri-add-line text-lg" />
                  </span>
                </summary>
                <div className="overflow-hidden">
                  <p className="max-w-2xl pb-7 pr-10 text-[14.5px] leading-[1.9] text-foreground-400">
                    {item.a}
                  </p>
                </div>
              </details>
            ))}
          </div>
        </div>
      </div>
    </section>
  )
}

export default FaqSection
