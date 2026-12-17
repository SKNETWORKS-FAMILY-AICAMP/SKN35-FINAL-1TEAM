import { useEffect, useRef, useState, type ReactNode } from 'react'

import { usePrefersReducedMotion } from './hero/usePrefersReducedMotion'

interface RevealProps {
  children: ReactNode
  delay?: number
  className?: string
}

// 화면에 들어오면 한 번만 페이드업.
// OS의 "동작 줄이기"가 켜져 있으면 움직이지 않고 처음부터 보인다 (인쇄할 때도 보임: index.css .reveal)
function Reveal({ children, delay = 0, className = '' }: RevealProps) {
  const ref = useRef<HTMLDivElement>(null)
  const reducedMotion = usePrefersReducedMotion()
  const [visible, setVisible] = useState(typeof IntersectionObserver === 'undefined')
  const shown = visible || reducedMotion

  useEffect(() => {
    const el = ref.current
    if (!el || shown) return

    const observer = new IntersectionObserver(
      (entries) => {
        if (entries.some((entry) => entry.isIntersecting)) {
          setVisible(true)
          observer.disconnect()
        }
      },
      { threshold: 0.16, rootMargin: '0px 0px -8% 0px' },
    )
    observer.observe(el)
    return () => observer.disconnect()
  }, [shown])

  return (
    <div
      ref={ref}
      style={reducedMotion ? undefined : { transitionDelay: `${delay}ms` }}
      className={`reveal ${reducedMotion ? '' : 'transition-all duration-700 ease-out'} ${shown ? 'translate-y-0 opacity-100' : 'translate-y-5 opacity-0'} ${className}`}
    >
      {children}
    </div>
  )
}

export default Reveal
