import { ApiError, invalidResponse, isRecord, request, requestStream } from './client'

export interface AnswerSource {
  doc: string
  version: string
  section: string
  document_id?: number | null
  version_id?: number | null
}

export interface AssistantAnswer {
  text: string
  sources: AnswerSource[]
}

/** 앞 대화 한 턴. 서버가 후속 질문("그 문서는?")을 독립 질문으로 바꾸는 데만 쓴다 */
export interface HistoryTurn {
  question: string
  answer: string
  /** 그 답의 출처 문서 ("요구사항정의서 v2"). "그 문서"가 무엇인지 찾는 데 쓴다 */
  sources?: string[]
}

export interface AskAssistantRequest {
  question: string
  project_id: number
  history?: HistoryTurn[]
}

export function isAnswerSource(value: unknown): value is AnswerSource {
  return isRecord(value) && typeof value.doc === 'string' && typeof value.version === 'string' && typeof value.section === 'string' &&
    (value.document_id == null || (typeof value.document_id === 'number' && Number.isSafeInteger(value.document_id) && value.document_id > 0)) &&
    (value.version_id == null || (typeof value.version_id === 'number' && Number.isSafeInteger(value.version_id) && value.version_id > 0))
}

function validateAnswer(value: unknown): AssistantAnswer {
  if (!isRecord(value) || typeof value.text !== 'string' || !Array.isArray(value.sources) || !value.sources.every(isAnswerSource)) throw invalidResponse()
  return { text: value.text, sources: value.sources }
}

export function askAssistant(body: AskAssistantRequest) {
  return request<unknown>('/assistant/ask', {
    method: 'POST',
    body: JSON.stringify(body),
  }).then(validateAnswer)
}

export interface AssistantStreamHandlers {
  /** 진행 단계 (질문 이해 중 → 문서 검색 중 → 답변 작성 중 → 근거 확인 중) */
  onStep: (label: string) => void
  /** 검증 전 답 글자. final 이 오면 확정 답으로 바뀐다 */
  onDelta: (text: string) => void
  /** 검증에 실패해 다시 쓴다: 지금까지 받은 글자를 지운다 */
  onReset: () => void
}

/** /assistant/ask/stream 의 SSE 를 읽어 final(확정 답)을 돌려준다. EventSource 는 Authorization 헤더를 못 보내 fetch 로 읽는다 */
export async function streamAssistant(
  body: AskAssistantRequest,
  handlers: AssistantStreamHandlers,
  signal?: AbortSignal,
): Promise<AssistantAnswer> {
  const res = await requestStream('/assistant/ask/stream', {
    method: 'POST',
    body: JSON.stringify(body),
    signal,
  })
  if (!res.body) throw invalidResponse()
  const reader = res.body.pipeThrough(new TextDecoderStream()).getReader()
  let buffer = ''

  try {
    for (;;) {
      const { value, done } = await reader.read()
      if (done) break
      buffer += value
      let boundary = /\r?\n\r?\n/.exec(buffer)
      while (boundary) {
        const block = buffer.slice(0, boundary.index)
        buffer = buffer.slice(boundary.index + boundary[0].length)
        boundary = /\r?\n\r?\n/.exec(buffer)
        const lines = block.split(/\r?\n/)
        const event = lines.find((line) => line.startsWith('event:'))?.slice(6).trim()
        const data = lines.filter((line) => line.startsWith('data:')).map((line) => line.slice(5).replace(/^ /, '')).join('\n')
        if (!event || !data) continue
        if (!['step', 'delta', 'reset', 'final', 'error'].includes(event)) continue
        let payload: unknown
        try { payload = JSON.parse(data) } catch { throw invalidResponse() }
        if (event === 'final') return validateAnswer(payload)
        if (event === 'reset') { handlers.onReset(); continue }
        if (!isRecord(payload)) throw invalidResponse()
        if (event === 'step' && typeof payload.label === 'string') handlers.onStep(payload.label)
        else if (event === 'delta' && typeof payload.text === 'string') handlers.onDelta(payload.text)
        else if (event === 'error') throw new ApiError(500, typeof payload.message === 'string' ? payload.message : '')
        else throw invalidResponse()
      }
    }
    throw new ApiError(500, '답변이 중간에 끊겼습니다.')
  } finally {
    await reader.cancel().catch(() => undefined)
    reader.releaseLock()
  }
}
