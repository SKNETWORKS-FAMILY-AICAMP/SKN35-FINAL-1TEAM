export const BASE_URL = import.meta.env?.VITE_API_BASE_URL ?? '/api/v1'
const TOKEN_KEY = 'accessToken'
let sessionGeneration = 0
let memoryToken: string | null = null
let memoryOnly = false
let refreshing: Promise<boolean> | null = null

function storeToken(token: string | null) {
  memoryToken = token
  try {
    if (token == null) sessionStorage.removeItem(TOKEN_KEY)
    else sessionStorage.setItem(TOKEN_KEY, token)
    memoryOnly = false
  } catch {
    memoryOnly = true
  }
}

// 토큰을 새로 설정하거나 로그아웃하면 이전 세션의 비동기 작업을 무효화한다.
export const tokenStorage = {
  get: () => {
    if (memoryOnly) return memoryToken
    try { return sessionStorage.getItem(TOKEN_KEY) } catch { return memoryToken }
  },
  set: (token: string) => {
    sessionGeneration++
    storeToken(token)
  },
  clear: () => {
    sessionGeneration++
    storeToken(null)
  },
}

export class ApiError extends Error {
  readonly status: number

  constructor(status: number, message: string) {
    super(message)
    this.name = 'ApiError'
    this.status = status
  }
}

export function errorMessage(err: unknown, fallback: string) {
  return err instanceof ApiError && err.status >= 400 && err.status < 500 && err.status !== 422 && err.message
    ? err.message
    : fallback
}

export function isRecord(value: unknown): value is Record<string, unknown> {
  return typeof value === 'object' && value !== null && !Array.isArray(value)
}

export function invalidResponse() {
  return new ApiError(502, '서버 응답 형식이 올바르지 않습니다.')
}

export function isStringArray(value: unknown): value is string[] {
  return Array.isArray(value) && value.every((item) => typeof item === 'string')
}

export function expect<T>(value: unknown, guard: (value: unknown) => value is T): T {
  if (!guard(value)) throw invalidResponse()
  return value
}

export function expectArray<T>(value: unknown, isItem: (value: unknown) => value is T): T[] {
  if (!Array.isArray(value) || !value.every(isItem)) throw invalidResponse()
  return value
}

async function toApiError(res: Response) {
  const body = await res.text()
  try {
    const payload: unknown = JSON.parse(body)
    if (isRecord(payload) && typeof payload.detail === 'string' && payload.detail.trim()) {
      return new ApiError(res.status, payload.detail)
    }
  } catch {
    // HTML 프록시 오류와 내부 응답 본문은 화면에 노출하지 않는다.
  }
  return new ApiError(res.status, '')
}

function send(path: string, init?: RequestInit) {
  const token = tokenStorage.get()
  const headers = new Headers(init?.headers)
  if (!(init?.body instanceof FormData) && !headers.has('Content-Type')) {
    headers.set('Content-Type', 'application/json')
  }
  if (token && !headers.has('Authorization')) headers.set('Authorization', `Bearer ${token}`)
  return fetch(`${BASE_URL}${path}`, { ...init, credentials: 'include', headers })
}

export function refreshAccessToken() {
  if (!tokenStorage.get()) return Promise.resolve(false)
  const generation = sessionGeneration
  refreshing ??= send('/auth/refresh', { method: 'POST' })
    .then(async (res) => {
      if (!res.ok) return false
      const payload: unknown = await res.json()
      if (generation !== sessionGeneration || !isRecord(payload) ||
          typeof payload.access_token !== 'string' || !payload.access_token.trim()) return false
      storeToken(payload.access_token)
      return true
    })
    .catch(() => false)
    .finally(() => { refreshing = null })
  return refreshing
}

// 로그아웃은 진행 중인 refresh 쿠키 교체가 끝난 뒤 서버 세션을 폐기한다.
export function waitForRefresh() {
  return refreshing ?? Promise.resolve(false)
}

async function authorizedResponse(path: string, init?: RequestInit) {
  const generation = sessionGeneration
  const token = tokenStorage.get()
  let res = await send(path, init)
  const authEndpoint = path.startsWith('/auth/')
  if (!authEndpoint && generation !== sessionGeneration) throw new ApiError(401, '')
  if (res.status === 401 && !authEndpoint && token) {
    const refreshed = token !== tokenStorage.get() || await refreshAccessToken()
    if (generation !== sessionGeneration) throw new ApiError(401, '')
    if (refreshed) res = await send(path, init)
  }
  if (!authEndpoint && generation !== sessionGeneration) throw new ApiError(401, '')
  if (!res.ok) throw await toApiError(res)
  return res
}

export async function request<T>(path: string, init?: RequestInit): Promise<T> {
  const res = await authorizedResponse(path, init)
  if (res.status === 204) return undefined as T
  const body = await res.text()
  // 200/202 빈 응답도 허용하는 기존 void API와 호환한다.
  if (!body.trim()) return undefined as T
  try {
    return JSON.parse(body) as T
  } catch {
    throw invalidResponse()
  }
}

function filenameFromDisposition(header: string | null) {
  if (!header) return null
  const encoded = /filename\*=utf-8''([^;]+)/i.exec(header)
  if (encoded) {
    try { return decodeURIComponent(encoded[1]) } catch { /* 일반 filename으로 복구 */ }
  }
  return /filename="?([^";]+)"?/i.exec(header)?.[1] ?? null
}

export async function requestFile(path: string, init?: RequestInit): Promise<{ blob: Blob; filename: string | null }> {
  const res = await authorizedResponse(path, init)
  return { blob: await res.blob(), filename: filenameFromDisposition(res.headers.get('Content-Disposition')) }
}

export async function requestBlob(path: string, init?: RequestInit): Promise<Blob> {
  return (await requestFile(path, init)).blob
}

export function saveFile(blob: Blob, filename: string) {
  const url = URL.createObjectURL(blob)
  const link = document.createElement('a')
  link.href = url
  link.download = filename
  document.body.appendChild(link)
  link.click()
  link.remove()
  setTimeout(() => URL.revokeObjectURL(url), 1000)
}

export async function requestStream(path: string, init?: RequestInit): Promise<Response> {
  const res = await authorizedResponse(path, init)
  if (!res.body) throw invalidResponse()
  return res
}
