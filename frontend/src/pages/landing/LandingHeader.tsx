import { useEffect, useRef, useState } from 'react'
import { Link } from 'react-router'

import { hasSession } from '../../hooks/useAuth'

const SECTION_LINKS = [
  { href: '#flow', label: '작동 방식' },
  { href: '#screens', label: '실제 화면' },
  { href: '#principles', label: '원칙' },
  { href: '#faq', label: 'FAQ' },
]

const SCROLLED_OFFSET = 24

function LandingHeader() {
  const [scrolled, setScrolled] = useState(false)
  const [menuOpen, setMenuOpen] = useState(false)
  const signedIn = hasSession()
  const headerRef = useRef<HTMLElement>(null)

  useEffect(() => {
    const onScroll = () => setScrolled(window.scrollY > SCROLLED_OFFSET)
    onScroll()
    window.addEventListener('scroll', onScroll, { passive: true })
    return () => window.removeEventListener('scroll', onScroll)
  }, [])

  // 모바일 메뉴: Esc·메뉴 바깥을 누르면 닫히고, 열려 있는 동안 뒤 페이지는 스크롤되지 않는다
  useEffect(() => {
    if (!menuOpen) return
    const onKey = (e: KeyboardEvent) => {
      if (e.key === 'Escape') setMenuOpen(false)
    }
    const onPointer = (e: PointerEvent) => {
      if (!headerRef.current?.contains(e.target as Node)) setMenuOpen(false)
    }
    const prevOverflow = document.body.style.overflow
    document.body.style.overflow = 'hidden'
    document.addEventListener('keydown', onKey)
    document.addEventListener('pointerdown', onPointer)
    return () => {
      document.body.style.overflow = prevOverflow
      document.removeEventListener('keydown', onKey)
      document.removeEventListener('pointerdown', onPointer)
    }
  }, [menuOpen])

  return (
    <header
      ref={headerRef}
      className={`fixed inset-x-0 top-0 z-50 transition-colors duration-300 ${scrolled ? 'border-b border-foreground-50/10 bg-background-950/80 backdrop-blur-xl' : 'border-b border-transparent'}`}
    >
      <div className="mx-auto flex h-[68px] w-full max-w-[1280px] items-center justify-between px-5 md:h-[76px] md:px-10">
        <Link to="/" className="flex cursor-pointer items-center gap-2.5">
          <span className="flex h-7 w-7 items-center justify-center rounded-sm border border-primary-400/30 bg-primary-500/10 text-primary-300">
            <i className="ri-brain-line text-[15px]" />
          </span>
          <span className="whitespace-nowrap text-[16px] font-medium tracking-[-0.02em] text-foreground-50">
            HEADY
          </span>
        </Link>

        <nav className="hidden items-center gap-10 md:flex" aria-label="주요 섹션">
          {SECTION_LINKS.map((link) => (
            <a
              key={link.href}
              href={link.href}
              className="whitespace-nowrap text-[14px] text-foreground-400 transition-colors hover:text-foreground-50"
            >
              {link.label}
            </a>
          ))}
        </nav>

        <div className="flex items-center gap-2">
          <Link
            to={signedIn ? '/dashboard' : '/login'}
            className="hidden h-9 cursor-pointer items-center whitespace-nowrap rounded-[3px] bg-foreground-50 px-4 text-[13px] font-medium text-background-950 transition hover:bg-foreground-100 sm:inline-flex"
          >
            {signedIn ? '대시보드로 이동' : '로그인'}
          </Link>
          <button
            type="button"
            onClick={() => setMenuOpen((open) => !open)}
            aria-label={menuOpen ? '메뉴 닫기' : '메뉴 열기'}
            aria-expanded={menuOpen}
            aria-controls="landing-mobile-menu"
            className="flex h-11 w-11 cursor-pointer items-center justify-center text-foreground-200 md:hidden"
          >
            <i className={`${menuOpen ? 'ri-close-line' : 'ri-menu-line'} text-xl`} />
          </button>
        </div>
      </div>

      {menuOpen && (
        <div
          id="landing-mobile-menu"
          className="border-t border-foreground-50/10 bg-background-950/95 px-5 pb-6 pt-3 backdrop-blur-xl md:hidden"
        >
          <nav className="flex flex-col" aria-label="모바일 섹션">
            {SECTION_LINKS.map((link) => (
              <a
                key={link.href}
                href={link.href}
                onClick={() => setMenuOpen(false)}
                className="border-b border-foreground-50/5 py-3.5 text-[15px] text-foreground-300"
              >
                {link.label}
              </a>
            ))}
          </nav>
          <Link
            to={signedIn ? '/dashboard' : '/login'}
            className="mt-5 flex h-11 w-full cursor-pointer items-center justify-center rounded-[3px] bg-foreground-50 text-[14px] font-medium text-background-950"
          >
            {signedIn ? '대시보드로 이동' : '로그인'}
          </Link>
        </div>
      )}
    </header>
  )
}

export default LandingHeader
