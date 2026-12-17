export const BASE_URL = import.meta.env.VITE_API_BASE_URL ?? '/api/v1'
const TOKEN_KEY = 'accessToken'

// TODO: 새로고침 시 refresh 쿠키로 재발급하도록 바꾼 뒤 access 토큰은 메모리에만 보관
export const tokenStorage = {
  get: () => sessionStorage.getItem(TOKEN_KEY),
  set: (token: string) => sessionStorage.setItem(TOKEN_KEY, token),
  clear: () => sessionStorage.removeItem(TOKEN_KEY),
}

export class ApiError extends Error {
  readonly status: number

  constructor(status: number, message: string) {
    super(message)
    this.name = 'ApiError'
    this.status = status
  }
}

// 백엔드가 4xx 로 준 안내 문구는 그대로 보여주고, 검증 오류(422)·서버 오류는 기본 문구로 바꾼다
export function errorMessage(err: unknown, fallback: string) {
  return err instanceof ApiError && err.status < 500 && err.status !== 422 ? err.message : fallback
}

// FastAPI 에러 응답 { detail } 에서 메시지만 꺼낸다
async function toApiError(res: Response) {
  const body = await res.text()
  try {
    const { detail } = JSON.parse(body) as { detail?: unknown }
    return new ApiError(res.status, typeof detail === 'string' ? detail : body)
  } catch {
    return new ApiError(res.status, body)
  }
}

function send(path: string, init?: RequestInit) {
  const token = tokenStorage.get()
  const isFormData = init?.body instanceof FormData

  return fetch(`${BASE_URL}${path}`, {
    ...init,
    credentials: 'include',
    headers: {
      ...(!isFormData && { 'Content-Type': 'application/json' }),
      ...(token && { Authorization: `Bearer ${token}` }),
      ...init?.headers,
    },
  })
}

let refreshing: Promise<boolean> | null = null

// refresh 토큰은 HttpOnly 쿠키라 본문 없이 호출. 동시에 여러 요청이 401 을 받아도 한 번만 재발급한다
export function refreshAccessToken() {
  refreshing ??= send('/auth/refresh', { method: 'POST' })
    .then(async (res) => {
      if (!res.ok) return false
      const { access_token } = (await res.json()) as { access_token: string }
      tokenStorage.set(access_token)
      return true
    })
    .catch(() => false)
    .finally(() => {
      refreshing = null
    })
  return refreshing
}

export async function request<T>(path: string, init?: RequestInit): Promise<T> {
  let res = await send(path, init)

  if (res.status === 401 && !path.startsWith('/auth/') && (await refreshAccessToken())) {
    res = await send(path, init)
  }
  if (!res.ok) {
    throw await toApiError(res)
  }
  if (res.status === 204) {
    return undefined as T
  }
  return res.json() as Promise<T>
}

// Content-Disposition 에서 파일명을 꺼낸다. 한글 파일명은 filename*=utf-8''... 로 온다
function filenameFromDisposition(header: string | null) {
  if (!header) return null
  const encoded = /filename\*=utf-8''([^;]+)/i.exec(header)
  if (encoded) return decodeURIComponent(encoded[1])
  return /filename="?([^";]+)"?/i.exec(header)?.[1] ?? null
}

// 파일 다운로드용: 본문(Blob)과 서버가 정한 파일명을 함께 받는다 (401 이면 request 와 같이 한 번 재발급 후 재시도)
export async function requestFile(
  path: string,
  init?: RequestInit,
): Promise<{ blob: Blob; filename: string | null }> {
  let res = await send(path, init)

  if (res.status === 401 && (await refreshAccessToken())) {
    res = await send(path, init)
  }
  if (!res.ok) {
    throw await toApiError(res)
  }
  const filename = filenameFromDisposition(res.headers.get('Content-Disposition'))
  return { blob: await res.blob(), filename }
}

export async function requestBlob(path: string, init?: RequestInit): Promise<Blob> {
  return (await requestFile(path, init)).blob
}

// 받은 파일을 브라우저 다운로드로 저장한다
export function saveFile(blob: Blob, filename: string) {
  const url = URL.createObjectURL(blob)
  const link = document.createElement('a')
  link.href = url
  link.download = filename
  link.click()
  URL.revokeObjectURL(url)
}

// 스트리밍(SSE)용: 본문을 읽지 않고 Response 를 돌려준다 (401 이면 request 와 같이 한 번 재발급 후 재시도)
export async function requestStream(path: string, init?: RequestInit): Promise<Response> {
  let res = await send(path, init)

  if (res.status === 401 && (await refreshAccessToken())) {
    res = await send(path, init)
  }
  if (!res.ok || !res.body) {
    throw await toApiError(res)
  }
  return res
}
