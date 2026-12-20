import { queryOptions } from '@tanstack/react-query'

import { BASE_URL, request } from './client'

// 백엔드 app/mcp_auth: AI 도구(MCP 클라이언트)는 OAuth로 연결하고, 웹에서는 내 연결을 보고 끊기만 한다
export type MCPScope =
  | 'mcp:connect'
  | 'documents:read'
  | 'documents:upload'
  | 'documents:submit'
  | 'documents:approve'
  | 'search:read'
  | 'offline_access'

export interface MCPConnection {
  token_id: number
  grant_id: string
  client_id: string
  name: string
  scopes: MCPScope[]
  created_at: string
  expires_at: string
  refresh_expires_at: string
  revoked_at: string | null
  last_used_at: string | null
}

// 화면에 보여 줄 권한 이름. 연결 자체(mcp:connect)는 모든 연결에 있어서 표시하지 않는다
export const SCOPE_LABEL: Partial<Record<MCPScope, string>> = {
  'documents:read': '문서 조회',
  'documents:upload': '파일 올리기',
  'documents:submit': '승인 요청',
  'documents:approve': '문서 승인·반려',
  'search:read': '검색',
  offline_access: '로그인 유지',
}

// 폐기되지 않았고, access 또는 refresh 토큰 중 하나라도 아직 유효하면 살아 있는 연결이다
export function isActiveConnection(c: MCPConnection, now = Date.now()) {
  if (c.revoked_at) return false
  const until = Math.max(Date.parse(c.expires_at), Date.parse(c.refresh_expires_at))
  return until > now
}

// API가 다른 출처(VITE_API_BASE_URL이 절대 주소)면 그 출처에, 아니면 지금 화면 출처에 묻는다
function apiOrigin() {
  return /^https?:\/\//.test(BASE_URL) ? new URL(BASE_URL).origin : window.location.origin
}

// AI 도구에 붙여 넣을 MCP 주소. 서버 설정(MCP_PUBLIC_BASE_URL)을 그대로 따르도록 표준 discovery에서 읽는다
async function fetchMcpServerUrl() {
  const fallback = `${apiOrigin()}/mcp/protocol/`
  try {
    const res = await fetch(`${apiOrigin()}/.well-known/oauth-protected-resource/mcp/protocol`)
    if (!res.ok) return fallback
    const body = (await res.json()) as { resource?: string }
    return body.resource || fallback
  } catch {
    return fallback
  }
}

export const mcpQueries = {
  serverUrl: () =>
    queryOptions({
      queryKey: ['mcp', 'server-url'],
      queryFn: fetchMcpServerUrl,
      staleTime: Infinity,
    }),
  connections: () =>
    queryOptions({
      queryKey: ['mcp', 'connections'],
      queryFn: () => request<MCPConnection[]>('/mcp-auth?limit=100'),
    }),
}

export function disconnectMcp(tokenId: number) {
  return request<void>(`/mcp-auth/${tokenId}`, { method: 'DELETE' })
}
