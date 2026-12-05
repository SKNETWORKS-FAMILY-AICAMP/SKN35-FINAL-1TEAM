import { useMutation, useQuery } from '@tanstack/react-query'
import { useState, type FormEvent } from 'react'
import { Link, useNavigate, useSearchParams } from 'react-router'

import { acceptAccountInvitation, verifyAccountInvitation } from '../api/auth'
import { errorMessage } from '../api/client'
import { useLogin } from '../hooks/useAuth'

const MIN_PASSWORD_LENGTH = 8
const MAX_PASSWORD_LENGTH = 128

const inputClass =
  'h-10 w-full rounded-md border border-background-600/70 bg-background-800/50 px-3 text-small text-foreground-100 outline-none transition focus:border-primary-500/60'

// 관리자가 엑셀로 등록한 직원이 초대 메일 링크로 들어와 비밀번호를 정하는 화면 (로그인 전)
function AccountInvitationPage() {
  const navigate = useNavigate()
  const [params] = useSearchParams()
  const token = params.get('token') ?? ''
  const loginMutation = useLogin()
  const [password, setPassword] = useState('')
  const [passwordConfirm, setPasswordConfirm] = useState('')
  const [error, setError] = useState('')

  const invitation = useQuery({
    queryKey: ['account-invitation', token],
    queryFn: () => verifyAccountInvitation(token),
    enabled: !!token,
    retry: false,
  })

  // 비밀번호를 정하면 같은 계정으로 바로 로그인한다. 로그인만 실패하면 로그인 화면으로 보낸다
  const acceptMutation = useMutation({
    mutationFn: () => acceptAccountInvitation(token, password),
    onSuccess: () =>
      loginMutation.mutate(
        { email: invitation.data!.email, password },
        {
          onSuccess: () => navigate('/dashboard', { replace: true }),
          onError: () => navigate('/login', { replace: true }),
        },
      ),
    onError: (err) =>
      setError(errorMessage(err, '비밀번호를 저장하지 못했습니다. 잠시 후 다시 시도해 주세요.')),
  })

  const handleSubmit = (e: FormEvent) => {
    e.preventDefault()
    if (password.length < MIN_PASSWORD_LENGTH || password.length > MAX_PASSWORD_LENGTH) {
      setError(
        `비밀번호는 ${MIN_PASSWORD_LENGTH}자 이상 ${MAX_PASSWORD_LENGTH}자 이하로 입력해 주세요.`,
      )
      return
    }
    if (password !== passwordConfirm) {
      setError('비밀번호가 서로 다릅니다.')
      return
    }
    setError('')
    acceptMutation.mutate()
  }

  const linkError = !token
    ? '초대 링크가 올바르지 않습니다. 메일의 링크를 다시 눌러 주세요.'
    : invitation.isError
      ? errorMessage(
          invitation.error,
          '초대 정보를 불러오지 못했습니다. 잠시 후 다시 시도해 주세요.',
        )
      : ''
  const busy = acceptMutation.isPending || loginMutation.isPending

  return (
    <div className="flex min-h-screen items-center justify-center px-4 py-10">
      <section className="panel w-full max-w-[400px] p-6 shadow-panel md:p-7">
        <p className="overline">계정 만들기</p>
        <h1 className="mt-3 text-heading text-foreground-50">비밀번호 설정</h1>

        {linkError ? (
          <>
            <p className="mt-4 flex items-start gap-1.5 rounded-md border border-red-400/30 bg-red-400/10 px-2.5 py-2 text-caption leading-relaxed text-red-200">
              <i className="ri-error-warning-line text-body" /> {linkError}
            </p>
            <Link
              to="/login"
              className="mt-4 flex h-10 w-full items-center justify-center rounded-md border border-background-600/80 text-small text-foreground-200 transition hover:bg-background-800/60"
            >
              로그인 화면으로
            </Link>
          </>
        ) : !invitation.data ? (
          <p className="mt-4 text-small text-foreground-500">초대 정보를 확인하는 중…</p>
        ) : (
          <>
            <p className="mt-1 text-caption leading-relaxed text-foreground-500">
              {invitation.data.company_name ?? '회사'} 관리자가 계정을 만들었습니다. 비밀번호를
              정하면 바로 로그인됩니다.
            </p>

            <dl className="mt-5 space-y-1.5 rounded-md border border-background-600/70 bg-background-800/40 px-3 py-2.5 text-small">
              {[
                ['이름', invitation.data.name],
                ['이메일', invitation.data.email],
                ['부서', invitation.data.dept_name ?? '부서 없음'],
              ].map(([label, value]) => (
                <div key={label} className="flex gap-3">
                  <dt className="w-12 shrink-0 text-foreground-500">{label}</dt>
                  <dd className="min-w-0 truncate text-foreground-100">{value}</dd>
                </div>
              ))}
            </dl>

            <form onSubmit={handleSubmit} className="mt-4 space-y-3" noValidate>
              {/* 비밀번호 관리자가 이메일과 함께 저장하도록 숨은 아이디 칸을 둔다 */}
              <input
                type="email"
                value={invitation.data.email}
                autoComplete="username"
                readOnly
                hidden
              />
              <label className="block">
                <span className="mb-1.5 block text-caption text-foreground-500">
                  비밀번호 ({MIN_PASSWORD_LENGTH}자 이상)
                </span>
                <input
                  type="password"
                  value={password}
                  onChange={(e) => setPassword(e.target.value)}
                  autoComplete="new-password"
                  className={inputClass}
                />
              </label>
              <label className="block">
                <span className="mb-1.5 block text-caption text-foreground-500">비밀번호 확인</span>
                <input
                  type="password"
                  value={passwordConfirm}
                  onChange={(e) => setPasswordConfirm(e.target.value)}
                  autoComplete="new-password"
                  className={inputClass}
                />
              </label>
              {error && (
                <p className="flex items-center gap-1.5 rounded-md border border-red-400/30 bg-red-400/10 px-2.5 py-2 text-caption text-red-200">
                  <i className="ri-error-warning-line text-body" /> {error}
                </p>
              )}
              <button
                type="submit"
                disabled={busy}
                className="h-10 w-full cursor-pointer whitespace-nowrap rounded-md bg-foreground-50 text-small font-semibold text-background-950 transition hover:bg-foreground-100 disabled:cursor-default disabled:opacity-60"
              >
                {busy ? '저장 중…' : '비밀번호 설정하고 시작하기'}
              </button>
            </form>
          </>
        )}
      </section>
    </div>
  )
}

export default AccountInvitationPage
