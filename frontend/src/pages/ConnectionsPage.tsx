import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query'
import { useEffect, useRef, useState } from 'react'

import { errorMessage } from '../api/client'
import { formatDateTime } from '../api/documents'
import {
  disconnectMcp,
  isActiveConnection,
  mcpQueries,
  SCOPE_LABEL,
  type MCPConnection,
} from '../api/mcpConnections'
import ConfirmDialog from '../components/ConfirmDialog'
import Page from '../components/Page'
import { QueryError, SkeletonRows } from '../components/QueryState'
import SegmentedTabs from '../components/SegmentedTabs'

type ClientId = 'claude' | 'chatgpt'

const CLIENT_TABS: { id: ClientId; label: string }[] = [
  { id: 'chatgpt', label: 'ChatGPT' },
  { id: 'claude', label: 'Claude' },
]

const MCP_SETUP_URL = 'https://subtly-dictation-pebbly.ngrok-free.dev/mcp/protocol'

const FINISH_STEPS = [
  { title: '인증 화면 기다리기', body: 'HEADY 사용자 인증 화면이 열릴 때까지 기다립니다.' },
  { title: 'HEADY 계정으로 인증', body: 'DB에 등록된 사용자 계정의 이메일과 비밀번호를 입력하고 로그인 및 연결 승인을 누릅니다.' },
  { title: '플러그인에서 인증 완료 확인', body: '플러그인 화면으로 돌아가 인증이 완료될 때까지 기다립니다.' },
]

const CHATGPT_STEPS = [
  { title: '플러그인 메뉴 접속', body: 'ChatGPT에서 플러그인 메뉴를 엽니다.' },
  { title: '사용자 지정 MCP 서버 추가', body: '추가 버튼을 누르고 사용자 지정 MCP 서버 추가를 선택합니다.' },
  { title: '서버 정보 입력 및 생성', body: `이름과 설명을 입력하고 연결 서버 URL에 ${MCP_SETUP_URL}을 입력합니다. 인증은 OAuth를 선택한 뒤 체크박스를 선택하고 플러그인으로 생성을 누릅니다.` },
  ...FINISH_STEPS,
]

const CLAUDE_STEPS = [
  { title: '플러그인 메뉴 접속', body: 'Claude에서 플러그인 메뉴를 엽니다.' },
  { title: '커스텀 커넥터 추가', body: '추가 버튼을 누르고 커스텀 커넥터를 선택합니다.' },
  { title: 'MCP 주소 입력 및 연결', body: `MCP URL에 ${MCP_SETUP_URL}을 입력합니다. 권한 영역이 자동으로 선택되는 것을 확인하고 연결을 누릅니다.` },
  ...FINISH_STEPS,
]

// 실제 MCP 도구(backend/app/mcp/tools)와 맞춘 설명. 도구가 늘면 여기도 함께 고친다
const CAPABILITIES = [
  {
    icon: 'ri-file-list-3-line',
    title: 'HEAD 문서 목록 보기',
    body: '열람 권한이 있는 프로젝트의 승인된 HEAD 문서만 보입니다.',
  },
  {
    icon: 'ri-download-2-line',
    title: '문서 내려받기',
    body: '5분 동안만 쓸 수 있는 링크를 만들고, 받을 때 권한을 다시 확인합니다.',
  },
  {
    icon: 'ri-upload-2-line',
    title: '파일 올리기',
    body: '채팅에 첨부한 파일을 올리고 변경 분석·영향 팀·요약을 확인합니다.',
  },
  {
    icon: 'ri-inbox-line',
    title: '내 승인 대기 문서 검토',
    body: '나에게 지정된 승인 대기 문서를 찾고 제출본의 상세 정보·요약·변경 내용을 확인합니다.',
  },
  {
    icon: 'ri-send-plane-line',
    title: '승인 요청 보내기',
    body: '승인 요청 권한을 연결하면 분석한 문서를 지정 승인권자에게 보냅니다. 기존 승인 정책이 적용됩니다.',
  },
]

function copyWithExecCommand(text: string): boolean {
  const previousFocus = document.activeElement
  const textarea = document.createElement('textarea')
  textarea.value = text
  textarea.readOnly = true
  textarea.style.position = 'fixed'
  textarea.style.top = '0'
  textarea.style.left = '0'
  textarea.style.opacity = '0'
  document.body.appendChild(textarea)
  try {
    textarea.focus({ preventScroll: true })
    textarea.select()
    textarea.setSelectionRange(0, text.length)
    return document.execCommand('copy')
  } catch {
    return false
  } finally {
    textarea.remove()
    if (previousFocus instanceof HTMLElement) previousFocus.focus({ preventScroll: true })
  }
}

function CopyButton({ text, label = '복사' }: { text: string; label?: string }) {
  const [status, setStatus] = useState<'idle' | 'copied' | 'failed'>('idle')
  const timer = useRef<number | undefined>(undefined)
  useEffect(() => () => window.clearTimeout(timer.current), [])
  return (
    <button
      type="button"
      onClick={async () => {
        let copied: boolean
        // HTTP 환경에서는 Clipboard API가 없으므로 클릭 처리 중 바로 대체 복사를 실행한다.
        if (window.isSecureContext && navigator.clipboard?.writeText) {
          try {
            await navigator.clipboard.writeText(text)
            copied = true
          } catch {
            copied = copyWithExecCommand(text)
          }
        } else {
          copied = copyWithExecCommand(text)
        }
        setStatus(copied ? 'copied' : 'failed')
        window.clearTimeout(timer.current)
        timer.current = window.setTimeout(() => setStatus('idle'), copied ? 1600 : 4000)
      }}
      className="inline-flex h-8 shrink-0 cursor-pointer items-center gap-1.5 whitespace-nowrap rounded-md border border-background-600/80 px-3 text-small text-foreground-200 transition hover:border-primary-500/40 hover:text-primary-200"
    >
      <i className={status === 'copied' ? 'ri-check-line text-accent-400' : status === 'failed' ? 'ri-error-warning-line text-amber-300' : 'ri-file-copy-line'} aria-hidden />
      <span aria-live="polite">{status === 'copied' ? '복사됨' : status === 'failed' ? '복사 실패' : label}</span>
    </button>
  )
}

function isLocalUrl(url: string) {
  try {
    const host = new URL(url).hostname
    return host === 'localhost' || host === '127.0.0.1' || host === '[::1]'
  } catch {
    return false
  }
}

function ConnectionsPage() {
  const queryClient = useQueryClient()
  const [client, setClient] = useState<ClientId>('chatgpt')
  const [target, setTarget] = useState<MCPConnection | null>(null)

  const serverUrl = useQuery(mcpQueries.serverUrl())
  const connections = useQuery(mcpQueries.connections())

  const disconnect = useMutation({
    mutationFn: (tokenId: number) => disconnectMcp(tokenId),
    onSuccess: () => {
      setTarget(null)
      queryClient.invalidateQueries({ queryKey: mcpQueries.connections().queryKey })
    },
  })

  const url = serverUrl.data ?? ''
  const active = (connections.data ?? []).filter((c) => isActiveConnection(c))

  return (
    <Page
      title="AI 도구 연결"
      meta="ChatGPT와 Claude에서 HEADY 문서를 조회하고 파일 분석과 승인 요청을 이어갈 수 있습니다."
    >
      <div className="grid grid-cols-[minmax(0,1fr)] gap-4 lg:grid-cols-[minmax(0,1fr)_340px]">
        <div className="space-y-4">
          <section className="panel p-5" aria-labelledby="mcp-url-title">
            <h2 id="mcp-url-title" className="text-subtitle font-semibold text-foreground-50">
              MCP 주소
            </h2>
            <p className="mt-1 text-small text-foreground-500">
              AI 도구에 이 주소를 넣으면 HEADY 로그인 화면이 열립니다. 비밀번호나 토큰을 AI 도구에
              따로 넣지 않습니다.
            </p>
            <div className="mt-3 flex items-center gap-2 rounded-md border border-background-700/80 bg-background-900/60 px-3 py-2">
              <code className="min-w-0 flex-1 truncate font-mono text-small text-foreground-100">
                {serverUrl.isPending ? '주소를 불러오는 중…' : url}
              </code>
              {url && <CopyButton text={url} />}
            </div>
            {url && isLocalUrl(url) && (
              <p className="mt-2 flex items-start gap-1.5 text-caption leading-relaxed text-amber-200/90">
                <i className="ri-information-line mt-px" aria-hidden />
                현재 주소는 이 컴퓨터 안에서만 접근할 수 있습니다. ChatGPT와 Claude에 연결하려면 외부에서
                접근할 수 있는 HTTPS MCP 주소를 사용해야 합니다.
              </p>
            )}
          </section>

          <section className="panel p-5" aria-labelledby="mcp-guide-title">
            <h2 id="mcp-guide-title" className="text-subtitle font-semibold text-foreground-50">
              연결 방법
            </h2>
            <SegmentedTabs
              className="mt-3"
              label="AI 도구"
              items={CLIENT_TABS}
              value={client}
              onChange={setClient}
            />
                <ol className="mt-4 space-y-4">
                  {(client === 'chatgpt' ? CHATGPT_STEPS : CLAUDE_STEPS).map((step, i) => (
                    <li key={step.title} className="flex gap-3">
                      <span className="flex h-6 w-6 shrink-0 items-center justify-center rounded-full border border-primary-500/30 bg-primary-500/10 text-caption tabular-nums text-primary-300">
                        {i + 1}
                      </span>
                      <div className="min-w-0">
                        <p className="text-body font-medium text-foreground-100">{step.title}</p>
                        <p className="mt-1 break-words text-small leading-relaxed text-foreground-400">
                          {step.body}
                        </p>
                      </div>
                    </li>
                  ))}
                </ol>
                <div className="mt-5 rounded-md border border-background-700/80 bg-background-900/60 p-3">
                  <p className="text-small font-medium text-foreground-200">연결 확인하기</p>
                  <p className="mt-1 text-small leading-relaxed text-foreground-400">
                    HEADY를 선택한 뒤 “내가 속한 프로젝트 목록을 보여줘”라고 요청해 보세요. 연결이
                    완료되면 아래 ‘연결된 도구’에도 표시됩니다.
                  </p>
                </div>
          </section>
        </div>

        <aside className="space-y-4">
          <section className="panel p-5" aria-labelledby="mcp-can-title">
            <h2 id="mcp-can-title" className="text-subtitle font-semibold text-foreground-50">
              AI 도구에서 할 수 있는 일
            </h2>
            <ul className="mt-3 space-y-3">
              {CAPABILITIES.map((item) => (
                <li key={item.title} className="flex gap-2.5">
                  <i className={`${item.icon} mt-0.5 text-body text-primary-400`} aria-hidden />
                  <span>
                    <span className="block text-body text-foreground-100">{item.title}</span>
                    <span className="block text-small leading-relaxed text-foreground-500">
                      {item.body}
                    </span>
                  </span>
                </li>
              ))}
            </ul>
            <p className="mt-4 border-t border-background-700/60 pt-3 text-small leading-relaxed text-foreground-400">
              웹에서와 같은 권한이 그대로 적용됩니다. 내가 볼 수 없는 프로젝트와 문서는 AI도 볼 수
              없습니다.
            </p>
          </section>
        </aside>
      </div>

      <section className="panel p-5" aria-labelledby="mcp-list-title">
        <h2 id="mcp-list-title" className="text-subtitle font-semibold text-foreground-50">
          연결된 도구 <span className="text-foreground-500">{active.length}</span>
        </h2>
        {connections.isPending ? (
          <SkeletonRows rows={2} className="mt-3" />
        ) : connections.isError ? (
          <QueryError
            compact
            message="연결 목록을 불러오지 못했습니다."
            onRetry={() => connections.refetch()}
          />
        ) : active.length === 0 ? (
          <p className="mt-3 text-small text-foreground-500">
            아직 연결한 AI 도구가 없습니다. 위 방법으로 연결하면 여기에 나타납니다.
          </p>
        ) : (
          <ul className="mt-2 divide-y divide-background-700/60">
            {active.map((c) => (
              <li key={c.token_id} className="flex flex-wrap items-center gap-x-4 gap-y-2 py-3">
                <span className="min-w-0 flex-1">
                  <span className="block truncate text-body text-foreground-100">{c.name}</span>
                  <span className="block text-caption text-foreground-500">
                    연결 {formatDateTime(c.created_at)} · 마지막 사용{' '}
                    {c.last_used_at ? formatDateTime(c.last_used_at) : '없음'}
                  </span>
                </span>
                <span className="flex flex-wrap gap-1.5">
                  {c.scopes
                    .filter((s) => SCOPE_LABEL[s])
                    .map((s) => (
                      <span
                        key={s}
                        className="rounded-sm border border-background-600/70 px-1.5 py-0.5 text-caption text-foreground-400"
                      >
                        {SCOPE_LABEL[s]}
                      </span>
                    ))}
                </span>
                <button
                  type="button"
                  onClick={() => {
                    disconnect.reset()
                    setTarget(c)
                  }}
                  className="shrink-0 cursor-pointer whitespace-nowrap rounded-md border border-background-600/70 px-2.5 py-1 text-caption text-foreground-300 transition hover:border-red-400/50 hover:text-red-300"
                >
                  연결 해제
                </button>
              </li>
            ))}
          </ul>
        )}
      </section>

      {target && (
        <ConfirmDialog
          title="연결을 해제할까요?"
          confirmLabel="연결 해제"
          danger
          pending={disconnect.isPending}
          error={
            disconnect.isError ? errorMessage(disconnect.error, '연결을 해제하지 못했습니다.') : ''
          }
          onConfirm={() => disconnect.mutate(target.token_id)}
          onClose={() => setTarget(null)}
        >
          {target.name}에서 더 이상 HEADY 문서를 볼 수 없습니다. 다시 쓰려면 그 도구에서 다시
          연결하면 됩니다.
        </ConfirmDialog>
      )}
    </Page>
  )
}

export default ConnectionsPage
