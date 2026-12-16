import impactImage from '../../assets/images/impact.jpg'
import Reveal from './Reveal'

const STATS = [
  { value: '3줄', label: '변경 요약', note: '영향받는 팀에는 알아야 할 것만 세 줄로 도착합니다.' },
  {
    value: '2일',
    label: '응답 없으면 리마인드',
    note: '알림을 받고 이틀이 지나도 응답이 없으면 한 번 더 알립니다.',
  },
  {
    value: '4단계',
    label: '제출 · 검토 · 승인 · 반영',
    note: '네 단계를 거친 변경만 HEAD가 됩니다.',
  },
]

function ImpactSection() {
  return (
    <section id="impact" className="relative overflow-hidden py-20 md:py-28">
      <div className="mx-auto grid w-full max-w-[1280px] items-center gap-10 px-5 md:grid-cols-12 md:gap-8 md:px-10">
        <Reveal className="md:col-span-5">
          <div className="relative aspect-[16/9] max-h-[480px] w-full overflow-hidden md:aspect-[4/5] rounded-[2px] bg-background-900">
            <img
              src={impactImage}
              loading="lazy"
              decoding="async"
              alt="작은 유리 조각들이 모여 하나의 구를 이룬 모습"
              className="absolute inset-0 h-full w-full object-cover object-center"
            />
          </div>
        </Reveal>

        <div className="flex flex-col md:col-span-7 md:ps-4 lg:ps-10">
          <span className="landing-kicker">Impact</span>
          <Reveal>
            <h2 className="mt-6 max-w-xl text-[clamp(1.9rem,3.6vw,3rem)] font-light leading-[1.14] tracking-[-0.04em] text-foreground-50">
              숫자로 보는 규칙
            </h2>
            <p className="mt-5 max-w-md text-[15px] leading-[1.85] text-foreground-400">
              HEADY가 모든 문서에 똑같이 적용하는 기준입니다.
            </p>
          </Reveal>

          <dl className="mt-10 flex flex-col md:mt-14">
            {STATS.map((stat, i) => (
              <Reveal key={stat.label} delay={i * 90}>
                <div className="flex flex-col gap-3 border-t border-foreground-50/10 py-6 md:py-8">
                  <div className="flex items-end justify-between gap-6">
                    <dd className="text-[clamp(2.6rem,6vw,4.6rem)] font-light leading-[0.9] tracking-[-0.05em] text-foreground-50">
                      {stat.value}
                    </dd>
                    <div className="flex max-w-[15rem] flex-col items-end gap-1 pb-1 text-right">
                      <dt className="text-[14px] font-medium text-foreground-100">{stat.label}</dt>
                      <span className="text-[13.5px] leading-relaxed text-foreground-500">
                        {stat.note}
                      </span>
                    </div>
                  </div>
                </div>
              </Reveal>
            ))}
          </dl>
        </div>
      </div>
    </section>
  )
}

export default ImpactSection
