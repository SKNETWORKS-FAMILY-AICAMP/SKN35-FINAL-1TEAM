import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query'
import { useState } from 'react'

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

type ClientId = 'claude-code' | 'cursor' | 'claude' | 'chatgpt'

const CLIENT_TABS: { id: ClientId; label: string }[] = [
  { id: 'claude-code', label: 'Claude Code' },
  { id: 'cursor', label: 'Cursor' },
  { id: 'claude', label: 'Claude' },
  { id: 'chatgpt', label: 'ChatGPT' },
]

// 도구마다 주소를 넣는 곳만 다르고, 그 뒤 HEADY 로그인·승인은 모두 같다
function clientGuide(id: ClientId, url: string): { steps: string[]; snippet?: string } {
  switch (id) {
    case 'claude-code':
      return {
        steps: [
          '터미널에서 아래 명령을 실행합니다.',
          'Claude Code에서 /mcp 를 입력하고 heady를 골라 로그인합니다.',
        ],
        snippet: `claude mcp add --transport http heady ${url}`,
      }
    case 'cursor':
      return {
        steps: [
          'Cursor 설정의 MCP 화면에서 새 서버를 추가하거나, ~/.cursor/mcp.json 에 아래 내용을 넣습니다.',
          'heady 옆의 로그인(Connect)을 누릅니다.',
        ],
        snippet: JSON.stringify({ mcpServers: { heady: { url } } }, null, 2),
      }
    case 'claude':
      return {
        steps: [
          '설정의 커넥터 메뉴에서 사용자 지정 커넥터를 추가합니다.',
          '이름은 HEADY, 주소는 위 MCP 주소를 붙여 넣고 연결을 누릅니다.',
        ],
      }
    case 'chatgpt':
      return {
        steps: [
          '설정의 커넥터(앱) 메뉴에서 새 커넥터를 만듭니다. 워크스페이스에 따라 개발자 모드를 먼저 켜야 할 수 있습니다.',
          '이름은 HEADY, 주소는 위 MCP 주소를 붙여 넣고 인증 방식은 OAuth를 고릅니다.',
        ],
      }
  }
}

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
    body: '채팅에 첨부한 파일을 올립니다. 분석과 승인 요청은 HEADY 화면에서 합니다.',
  },
]

function CopyButton({ text, label = '복사' }: { text: string; label?: string }) {
  const [copied, setCopied] = useState(false)
  return (
    <button
      type="button"
      onClick={async () => {
        try {
          await navigator.clipboard.writeText(text)
          setCopied(true)
          window.setTimeout(() => setCopied(false), 1600)
        } catch {
          setCopied(false)
        }
      }}
      className="inline-flex h-8 shrink-0 cursor-pointer items-center gap-1.5 whitespace-nowrap rounded-md border border-background-600/80 px-3 text-small text-foreground-200 transition hover:border-primary-500/40 hover:text-primary-200"
    >
      <i className={copied ? 'ri-check-line text-accent-400' : 'ri-file-copy-line'} aria-hidden />
      <span aria-live="polite">{copied ? '복사됨' : label}</span>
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
  const [client, setClient] = useState<ClientId>('claude-code')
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
  const guide = clientGuide(client, url)
  const active = (connections.data ?? []).filter((c) => isActiveConnection(c))

  return (
    <Page
      title="AI 도구 연결"
      meta="Claude·ChatGPT·Cursor 같은 AI 도구에서 HEAD 문서를 바로 찾고 받아 볼 수 있습니다."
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
                지금은 이 컴퓨터 안의 주소라 같은 컴퓨터에서 실행하는 Claude Code·Cursor만
                연결됩니다. Claude·ChatGPT 웹은 배포된 https 주소가 필요합니다.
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
            <ol className="mt-4 space-y-2.5">
              {[
                ...guide.steps,
                '브라우저에 HEADY 승인 화면이 열리면 계정으로 로그인하고 허용을 누릅니다.',
              ].map((step, i) => (
                <li key={step} className="flex gap-2.5 text-body text-foreground-300">
                  <span className="flex h-5 w-5 shrink-0 items-center justify-center rounded-full border border-background-600 text-caption tabular-nums text-foreground-400">
                    {i + 1}
                  </span>
                  <span className="leading-relaxed">{step}</span>
                </li>
              ))}
            </ol>
            {guide.snippet && url && (
              <div className="mt-4 overflow-hidden rounded-md border border-background-700/80 bg-background-900/60">
                <div className="flex items-center justify-end border-b border-background-700/60 px-2 py-1.5">
                  <CopyButton text={guide.snippet} />
                </div>
                <pre className="overflow-x-auto px-3 py-3 font-mono text-small leading-relaxed text-foreground-100">
                  {guide.snippet}
                </pre>
              </div>
            )}
            <p className="mt-3 text-caption text-foreground-500">
              도구의 메뉴 이름은 버전에 따라 조금씩 다를 수 있습니다.
            </p>
          </section>
        </div>

        <aside className="space-y-4">
          <section className="panel p-5" aria-labelledby="mcp-can-title">
            <h2 id="mcp-can-title" className="text-subtitle font-semibold text-foreground-50">
              AI가 할 수 있는 일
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
