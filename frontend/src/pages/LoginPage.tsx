import { useState, type FormEvent } from 'react'
import { Link, useLocation, useNavigate } from 'react-router'

import { MIN_PASSWORD_LENGTH } from '../api/auth'
import { ApiError } from '../api/client'
import { useLogin } from '../hooks/useAuth'
import SegmentedTabs from '../components/SegmentedTabs'
import SignupForm, { type SignupKind } from './SignupForm'

type AuthMode = 'login' | SignupKind

const AUTH_TABS: { key: AuthMode; label: string }[] = [
  { key: 'login', label: '로그인' },
  { key: 'employee', label: '직원 가입' },
  { key: 'company', label: '회사 등록' },
]

const MODE_COPY: Record<AuthMode, { title: string; desc: string }> = {
  login: {
    title: '프로젝트로 돌아가기',
    desc: '회사 이메일로 로그인하면 참여 중인 프로젝트만 보입니다.',
  },
  employee: {
    title: '직원으로 가입하기',
    desc: '등록된 회사 메일로 인증한 뒤 부서를 골라 가입합니다. 프로젝트와 팀은 관리자가 배정합니다.',
  },
  company: {
    title: '회사 워크스페이스 만들기',
    desc: '회사 메일 도메인으로 워크스페이스를 만들고 관리자 계정으로 시작합니다.',
  },
}

const FEATURES = [
  {
    icon: 'ri-file-shield-2-line',
    title: '승인된 문서만 HEAD',
    desc: '버전은 문서마다 따로, 이전 버전과 나란히 비교',
  },
  {
    icon: 'ri-user-shared-line',
    title: 'AI가 영향 팀을 먼저 제안',
    desc: '제출자는 불필요한 팀만 덜어냅니다',
  },
  {
    icon: 'ri-check-double-line',
    title: '확인까지 추적',
    desc: '미확인 빨간 점, 2일 리마인드, 팀별 현황',
  },
]

// 로그인 화면 하단의 테스트 계정 버튼. 전체 목업이면 src/mocks/data.ts 계정, 아니면 실제 DB 계정
// TODO: 발표·시연이 끝나면 운영 화면에서는 숨기기 (비밀번호가 화면에 그대로 채워진다)
const IS_FULL_MOCK = import.meta.env.DEV && import.meta.env.VITE_API_MOCKING === 'all'
const DEMO_PASSWORD = 'brain2026!'
const MOCK_ACCOUNTS = [
  { email: 'minjun.kim@hedy.co.kr', name: '김민준', team: 'PMO', role: 'PM' },
  { email: 'yujin.choi@hedy.co.kr', name: '최유진', team: '기획팀', role: 'PL' },
  { email: 'gildong.hong@hedy.co.kr', name: '홍길동', team: '기획팀', role: '멤버' },
  { email: 'seoyeon.park@hedy.co.kr', name: '박서연', team: '주문·결제 개발', role: '멤버' },
  { email: 'doyun.lee@hedy.co.kr', name: '이도윤', team: '프로젝트 없음', role: 'PL 초대' },
]
// 실제 DB 계정 = docker/postgres/init/03_seed.sql 의 팀 공통 시드. 시드를 바꾸면 같이 고친다
const DB_ACCOUNTS = [
  { email: 'admin@hedy.co.kr', name: '관리자', team: '경영지원팀', role: '어드민' },
  { email: 'minjun.kim@hedy.co.kr', name: '김민준', team: 'PMO', role: 'PM' },
  { email: 'yujin.choi@hedy.co.kr', name: '최유진', team: '기획팀', role: 'PL' },
  { email: 'doyun.lee@hedy.co.kr', name: '이도윤', team: '주문·결제 개발', role: 'PL' },
  { email: 'gildong.hong@hedy.co.kr', name: '홍길동', team: '기획팀', role: '멤버' },
  { email: 'seoyeon.park@hedy.co.kr', name: '박서연', team: '주문·결제 개발', role: '멤버' },
  { email: 'guest@hedy.co.kr', name: '게스트', team: '프로젝트 없음', role: '게스트' },
]
const DEMO_ACCOUNTS = IS_FULL_MOCK ? MOCK_ACCOUNTS : DB_ACCOUNTS

const inputClass =
  'h-10 w-full rounded-md border border-background-600/70 bg-background-800/50 px-3 text-small text-foreground-100 outline-none transition focus:border-primary-500/60'

function LoginPage() {
  const navigate = useNavigate()
  const location = useLocation()
  const loginMutation = useLogin()
  const [mode, setMode] = useState<AuthMode>('login')
  const [email, setEmail] = useState('')
  const [password, setPassword] = useState('')
  const [error, setError] = useState('')

  const state = location.state as { from?: string; expired?: boolean } | null
  const redirectTo = state?.from ?? '/dashboard'

  const handleSubmit = (e: FormEvent) => {
    e.preventDefault()
    if (!email.includes('@') || password.length < MIN_PASSWORD_LENGTH) {
      setError(`회사 이메일과 ${MIN_PASSWORD_LENGTH}자 이상의 비밀번호를 입력해 주세요.`)
      return
    }
    setError('')
    loginMutation.mutate(
      { email, password },
      {
        onSuccess: () => navigate(redirectTo, { replace: true }),
        onError: (err) =>
          setError(
            err instanceof ApiError && err.status === 401
              ? '이메일 또는 비밀번호가 올바르지 않습니다.'
              : '로그인에 실패했습니다. 잠시 후 다시 시도해 주세요.',
          ),
      },
    )
  }

  // 가입이 끝나면 같은 계정으로 바로 로그인한다. 실패하면 로그인 탭에서 다시 시도하게 한다
  const handleSignupComplete = (signupEmail: string, signupPassword: string) => {
    loginMutation.mutate(
      { email: signupEmail, password: signupPassword },
      {
        onSuccess: () => navigate('/dashboard', { replace: true }),
        onError: () => {
          setMode('login')
          setEmail(signupEmail)
          setPassword('')
          setError('가입은 완료되었습니다. 로그인해 주세요.')
        },
      },
    )
  }

  const fillDemoAccount = (demoEmail: string) => {
    setMode('login')
    setEmail(demoEmail)
    setPassword(DEMO_PASSWORD)
    setError('')
  }

  return (
    <div className="relative flex min-h-screen flex-col">
      <header className="flex h-16 items-center px-4 md:px-10">
        <Link to="/" className="flex cursor-pointer items-center gap-2.5">
          <span className="flex h-8 w-8 items-center justify-center rounded-md border border-primary-500/30 bg-primary-500/10 text-primary-400">
            <i className="ri-brain-line text-base" />
          </span>
          <span className="text-lead font-semibold tracking-[0.04em] text-foreground-50">
            HEADY
          </span>
        </Link>
      </header>

      <main className="mx-auto grid w-full max-w-[1120px] flex-1 grid-cols-1 items-center gap-10 px-4 py-8 md:px-10 lg:grid-cols-2 lg:gap-16">
        <section className="hidden lg:block">
          <p className="overline">변경 전파 누락을 없애는 한 곳</p>
          <h1 className="mt-4 text-[44px] leading-[1.12] text-foreground-50">
            <span className="font-semibold">확정</span>은 여기서,
            <br />
            <span className="font-light text-foreground-200">전달</span>은 자동으로.
          </h1>
          <p className="mt-4 max-w-md text-body leading-[1.85] text-foreground-400">
            팀 안 작업은 원래 쓰던 도구에서 그대로. 확정하려는 산출물만 한 번 올리면, 승인된 문서가
            기준(HEAD)이 되고 영향받는 팀에 검증된 3줄 요약이 먼저 도착합니다.
          </p>
          <div className="mt-8 space-y-3">
            {FEATURES.map((feature) => (
              <div key={feature.title} className="flex items-start gap-3">
                <span className="mt-0.5 flex h-8 w-8 shrink-0 items-center justify-center rounded-md border border-background-600/70 bg-background-800/50 text-primary-300">
                  <i className={`${feature.icon} text-subtitle`} />
                </span>
                <div>
                  <p className="text-small text-foreground-100">{feature.title}</p>
                  <p className="mt-0.5 text-caption text-foreground-500">{feature.desc}</p>
                </div>
              </div>
            ))}
          </div>
          <p className="mt-8 border-l-2 border-primary-500/40 pl-3 text-caption leading-relaxed text-foreground-500">
            상대에게 먼저 알려주는 push 방식. 사람이 물어봐야 답하는 검색 도구와 다릅니다.
          </p>
        </section>

        {/* 데스크톱에서는 높이를 화면에 맞춰 고정한다. 탭이 바뀌어도 왼쪽이 움직이지 않고, 넘치는 내용은 패널 안에서 스크롤된다 */}
        <section className="panel mx-auto flex w-full max-w-[400px] flex-col p-6 shadow-panel md:p-7 lg:h-[min(780px,calc(100dvh-8rem))]">
          <SegmentedTabs
            fill
            label="로그인 방식"
            items={AUTH_TABS.map((tab) => ({ id: tab.key, label: tab.label }))}
            value={mode}
            onChange={(next) => {
              setMode(next)
              setError('')
            }}
          />

          <h2 className="mt-5 text-heading text-foreground-50">{MODE_COPY[mode].title}</h2>
          <p className="mt-1 text-caption leading-relaxed text-foreground-500">
            {MODE_COPY[mode].desc}
          </p>

          {mode !== 'login' ? (
            <div className="-mx-1 mb-5 min-h-0 flex-1 overflow-y-auto px-1">
              <SignupForm
                key={mode}
                kind={mode}
                loggingIn={loginMutation.isPending}
                onComplete={handleSignupComplete}
              />
            </div>
          ) : (
            <form onSubmit={handleSubmit} className="mt-5 shrink-0 space-y-3" noValidate>
              <label className="block">
                <span className="mb-1.5 block text-caption text-foreground-500">회사 이메일</span>
                <input
                  type="email"
                  value={email}
                  onChange={(e) => setEmail(e.target.value)}
                  autoComplete="email"
                  className={inputClass}
                />
              </label>
              <label className="block">
                <span className="mb-1.5 block text-caption text-foreground-500">비밀번호</span>
                <input
                  type="password"
                  value={password}
                  onChange={(e) => setPassword(e.target.value)}
                  autoComplete="current-password"
                  className={inputClass}
                />
              </label>
              {state?.expired && !error && (
                <p
                  role="status"
                  className="flex items-start gap-1.5 rounded-md border border-amber-400/30 bg-amber-400/10 px-2.5 py-2 text-caption leading-relaxed text-amber-200"
                >
                  <i className="ri-time-line mt-0.5 text-body" />
                  로그인이 만료되었거나 다른 곳에서 로그인해 종료되었습니다. 다시 로그인하면 보던
                  화면으로 돌아갑니다.
                </p>
              )}
              {error && (
                <p className="flex items-center gap-1.5 rounded-md border border-red-400/30 bg-red-400/10 px-2.5 py-2 text-caption text-red-200">
                  <i className="ri-error-warning-line text-body" /> {error}
                </p>
              )}
              <button
                type="submit"
                disabled={loginMutation.isPending}
                className="h-10 w-full cursor-pointer whitespace-nowrap rounded-md bg-foreground-50 text-small font-semibold text-background-950 transition hover:bg-foreground-100"
              >
                로그인
              </button>
            </form>
          )}

          {mode === 'login' && DEMO_ACCOUNTS.length > 0 && (
            <div className="mb-5 mt-5 flex min-h-0 flex-1 flex-col">
              <p className="shrink-0 text-caption uppercase tracking-[0.18em] text-foreground-600">
                데모 계정
              </p>
              <div className="-mx-1 mt-2 min-h-0 flex-1 space-y-1.5 overflow-y-auto px-1 pb-1">
                {DEMO_ACCOUNTS.map((account) => (
                  <button
                    key={account.email}
                    type="button"
                    onClick={() => fillDemoAccount(account.email)}
                    className={`flex w-full cursor-pointer items-center justify-between gap-2 rounded-md border px-3 py-2 text-left transition ${email === account.email ? 'border-primary-500/50 bg-primary-500/10' : 'border-background-600/70 hover:border-background-500 hover:bg-background-800/60'}`}
                  >
                    <span className="min-w-0">
                      <span className="block truncate text-small text-foreground-100">
                        {account.name} · {account.team}
                      </span>
                      <span className="block truncate text-caption text-foreground-500">
                        {account.email}
                      </span>
                    </span>
                    <span className="shrink-0 rounded-full border border-background-600/70 px-2 py-0.5 text-caption text-foreground-300">
                      {account.role}
                    </span>
                  </button>
                ))}
              </div>
            </div>
          )}

          <div className="mt-auto shrink-0 border-t border-background-700/60 pt-4">
            <p className="flex items-center gap-1.5 text-caption leading-relaxed text-foreground-500">
              <i className="ri-information-line text-small text-primary-400" />
              게스트(고객사)는 초대받은 프로젝트의 ‘외부 공유’ 문서만 열람합니다.
            </p>
          </div>
        </section>
      </main>
    </div>
  )
}

export default LoginPage
