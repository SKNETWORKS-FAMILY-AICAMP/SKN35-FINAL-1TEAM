import { useEffect, useRef, useState, type FormEvent } from 'react'
import { Link } from 'react-router'

const PERMISSIONS: Record<string, { icon: string; title: string; description: string }> = {
  'mcp:connect': { icon: 'ri-link', title: 'HEADY MCP 연결', description: 'AI 도구에서 HEADY를 사용합니다.' },
  'documents:read': { icon: 'ri-file-list-3-line', title: '승인된 문서 열람', description: '접근 가능한 프로젝트의 HEAD 문서를 확인하고 내려받습니다.' },
  'documents:upload': { icon: 'ri-upload-2-line', title: '문서 업로드 및 분석', description: '첨부 파일을 올리고 변경 분석 결과를 확인합니다.' },
  'documents:submit': { icon: 'ri-send-plane-line', title: '승인 요청 보내기', description: '산출물을 지정 승인권자에게 제출합니다.' },
  'documents:approve': { icon: 'ri-task-line', title: '문서 승인 및 반려', description: '지정 승인권자로서 문서를 승인하거나 반려합니다.' },
  'search:read': { icon: 'ri-search-line', title: '문서 검색', description: '접근 가능한 문서를 검색합니다.' },
  'offline_access': { icon: 'ri-refresh-line', title: '연결 유지', description: '다시 로그인하지 않고 연결을 갱신합니다.' },
}

type ConsentContext = { client_name: string; callback_host: string; scopes: string[] }

async function oauthResponse(response: Response) {
  const body = await response.json()
  if (!response.ok) throw new Error(body.error_description || '인증 요청을 처리할 수 없습니다.')
  return body
}

export default function McpAuthorizePage() {
  const [flow] = useState(() => {
    const params = new URLSearchParams(window.location.search)
    return { flow_id: params.get('flow_id') ?? '', csrf_token: params.get('csrf_token') ?? '' }
  })
  const [context, setContext] = useState<ConsentContext | null>(null)
  const [error, setError] = useState('')
  const [pending, setPending] = useState(false)
  const submitting = useRef(false)

  useEffect(() => {
    const controller = new AbortController()
    if (!flow.flow_id || !flow.csrf_token) return
    fetch(`/mcp/oauth/consent?${new URLSearchParams(flow)}`, {
      credentials: 'same-origin', cache: 'no-store', signal: controller.signal,
    }).then(oauthResponse).then(setContext).catch(err => {
      if (!controller.signal.aborted) setError(err instanceof Error ? err.message : '인증 화면을 불러오지 못했습니다.')
    })
    return () => controller.abort()
  }, [flow])

  async function submit(form: HTMLFormElement, decision: 'approve' | 'deny') {
    if (submitting.current) return
    submitting.current = true
    setPending(true)
    setError('')
    const data = new FormData(form)
    const body = new URLSearchParams({ ...flow, decision })
    if (decision === 'approve') {
      body.set('email', String(data.get('email') ?? ''))
      body.set('password', String(data.get('password') ?? ''))
    }
    try {
      const result = await oauthResponse(await fetch('/mcp/oauth/consent', {
        method: 'POST', credentials: 'same-origin', cache: 'no-store', body,
      }))
      form.reset()
      window.location.assign(result.redirect_uri)
    } catch (err) {
      setError(err instanceof Error ? err.message : '인증 요청을 처리하지 못했습니다.')
      setPending(false)
      submitting.current = false
    }
  }

  function approve(event: FormEvent<HTMLFormElement>) {
    event.preventDefault()
    void submit(event.currentTarget, 'approve')
  }

  const permissions = (context?.scopes ?? []).map(scope => PERMISSIONS[scope] ?? {
    icon: 'ri-shield-line', title: scope, description: '',
  })
  const missingFlow = !flow.flow_id || !flow.csrf_token

  return (
    <div className="flex min-h-screen flex-col bg-background-950">
      <header className="flex h-16 shrink-0 items-center justify-between border-b border-background-700/40 px-5 md:px-10">
        <Link to="/" className="flex items-center gap-2.5" aria-label="HEADY 홈">
          <span className="flex h-8 w-8 items-center justify-center rounded-md border border-primary-500/30 bg-primary-500/10 text-primary-400">
            <i className="ri-brain-line text-base" aria-hidden="true" />
          </span>
          <span className="text-lead font-semibold tracking-[0.04em] text-foreground-50">HEADY</span>
        </Link>
        <span className="rounded-full border border-background-600/70 px-3 py-1 text-caption text-foreground-500">AI 도구 연결</span>
      </header>

      <main className="mx-auto flex w-full max-w-[500px] flex-1 flex-col justify-center px-5 py-10 md:py-14">
        <div className="mb-7 flex items-center justify-center gap-4" aria-hidden="true">
          <span className="flex h-14 w-14 items-center justify-center rounded-lg border border-primary-500/30 bg-primary-500/10 text-2xl text-primary-300"><i className="ri-brain-line" /></span>
          <span className="flex items-center gap-2 text-background-500"><span className="h-px w-6 bg-background-600" /><i className="ri-link" /><span className="h-px w-6 bg-background-600" /></span>
          <span className="flex h-14 w-14 items-center justify-center rounded-lg border border-background-600 bg-background-800 text-2xl text-foreground-100"><i className="ri-chat-ai-line" /></span>
        </div>

        <section className="panel overflow-hidden shadow-panel" aria-labelledby="authorize-title">
          {!context ? (
            <div className="px-6 py-10 text-center md:px-8" role="status">
              <h1 id="authorize-title" className="text-heading font-semibold text-foreground-50">{missingFlow || error ? '인증 요청을 확인해 주세요' : '연결 정보를 확인하고 있어요'}</h1>
              <p className="mt-3 text-body leading-relaxed text-foreground-400">{error || (missingFlow ? 'AI 도구에서 HEADY 연결을 다시 시작해 주세요.' : '잠시만 기다려 주세요.')}</p>
            </div>
          ) : (
            <>
              <div className="border-b border-background-700/60 p-6 md:px-8">
                <p className="text-caption font-medium tracking-[0.14em] text-primary-400">AI 도구 연결</p>
                <h1 id="authorize-title" className="mt-2 break-words text-[25px] font-semibold tracking-tight text-foreground-50">{context.client_name}에 HEADY 연결</h1>
                <p className="mt-2 text-body leading-relaxed text-foreground-400">HEADY 계정으로 로그인하고<br />앱이 사용할 권한을 확인해 주세요.</p>
                <div className="mt-5 flex items-center justify-between rounded-md border border-background-600/60 bg-background-800/50 px-3 py-2.5 text-small">
                  <span className="text-foreground-500">연결 요청 앱</span>
                  <span className="flex items-center gap-2 font-medium text-foreground-100"><i className="ri-chat-ai-line text-primary-300" aria-hidden="true" />{context.client_name}</span>
                </div>
              </div>

              <p className="break-all px-6 pt-3 text-caption text-foreground-500 md:px-8">연결 대상: {context.callback_host}</p>
              <div className="p-6 md:px-8">
                <h2 className="text-small font-medium text-foreground-200">요청하는 권한</h2>
                <ul className="mt-4 space-y-4">
                  {permissions.map(permission => (
                    <li key={permission.title} className="flex gap-3">
                      <i className={`${permission.icon} mt-0.5 text-subtitle text-primary-300`} aria-hidden="true" />
                      <div><p className="text-small text-foreground-100">{permission.title}</p><p className="mt-0.5 text-caption leading-relaxed text-foreground-500">{permission.description}</p></div>
                    </li>
                  ))}
                </ul>
                <p className="mt-5 rounded-md bg-primary-500/5 px-3 py-2.5 text-caption leading-relaxed text-foreground-400"><i className="ri-information-line mr-1.5 text-primary-400" aria-hidden="true" />내 계정에 허용된 프로젝트와 문서 범위에서 연결됩니다. 연결 후 설정에서 해제할 수 있습니다.</p>

                <form onSubmit={approve} className="mt-6 space-y-4">
                  <label className="block text-small text-foreground-300">회사 이메일
                    <input type="email" name="email" required autoComplete="username" placeholder="name@company.com" className="mt-2 h-11 w-full rounded-md border border-background-600/70 bg-background-800/50 px-3 text-body text-foreground-100 outline-none transition placeholder:text-foreground-600 focus:border-primary-500/60 focus:ring-2 focus:ring-primary-500/10" />
                  </label>
                  <label className="block text-small text-foreground-300">비밀번호
                    <input type="password" name="password" required autoComplete="current-password" placeholder="비밀번호를 입력해 주세요" className="mt-2 h-11 w-full rounded-md border border-background-600/70 bg-background-800/50 px-3 text-body text-foreground-100 outline-none transition placeholder:text-foreground-600 focus:border-primary-500/60 focus:ring-2 focus:ring-primary-500/10" />
                  </label>
                  <p className="text-caption text-red-300" role="alert">{error}</p>
                  <button type="submit" disabled={pending} className="flex h-11 w-full cursor-pointer items-center justify-center gap-2 rounded-md bg-foreground-50 text-body font-semibold text-background-950 transition hover:bg-foreground-200">{pending ? '처리 중…' : '로그인 및 연결 승인'}<i className="ri-arrow-right-line" aria-hidden="true" /></button>
                  <button type="button" disabled={pending} onClick={event => { const form = event.currentTarget.form; if (form) void submit(form, 'deny') }} className="h-10 w-full cursor-pointer rounded-md border border-background-600/70 text-small text-foreground-300 transition hover:bg-background-800 hover:text-foreground-50">취소</button>
                </form>
              </div>
            </>
          )}
        </section>
        <p className="mt-5 text-center text-caption leading-relaxed text-foreground-500">HEADY · 승인된 문서를 기준으로, 함께 일하는 AI</p>
      </main>
    </div>
  )
}
