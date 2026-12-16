import { Link } from 'react-router'

import { hasSession } from '../../hooks/useAuth'

interface CtaButtonsProps {
  className?: string
  showTour?: boolean // 페이지 끝(마무리 섹션)에서는 위로 되돌아가는 "작동 방식 보기"를 뺀다
}

function CtaButtons({ className = '', showTour = true }: CtaButtonsProps) {
  const signedIn = hasSession()
  return (
    <div className={`flex flex-wrap items-center justify-center gap-3 ${className}`}>
      <Link
        to={signedIn ? '/dashboard' : '/login'}
        className="inline-flex h-11 cursor-pointer items-center whitespace-nowrap rounded-[3px] bg-foreground-50 px-6 text-[14px] font-medium text-background-950 transition hover:bg-foreground-100"
      >
        {signedIn ? '대시보드로 이동' : '로그인하고 시작하기'}
      </Link>
      {showTour && (
        <a
          href="#capabilities"
          className="inline-flex h-11 cursor-pointer items-center whitespace-nowrap rounded-[3px] border border-foreground-50/20 px-6 text-[14px] text-foreground-100 transition hover:border-foreground-50/40 hover:bg-foreground-50/5"
        >
          작동 방식 보기
        </a>
      )}
    </div>
  )
}

export default CtaButtons
