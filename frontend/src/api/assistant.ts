import { ApiError, request, requestStream } from './client'

export interface AnswerSource {
  doc: string
  version: string
  section: string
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

export function askAssistant(body: AskAssistantRequest) {
  return request<AssistantAnswer>('/assistant/ask', {
    method: 'POST',
    body: JSON.stringify(body),
  })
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
  const reader = res.body!.pipeThrough(new TextDecoderStream()).getReader()
  let buffer = ''

  for (;;) {
    const { value, done } = await reader.read()
    if (done) break
    buffer += value
    let boundary = buffer.indexOf('\n\n')
    while (boundary !== -1) {
      const block = buffer.slice(0, boundary)
      buffer = buffer.slice(boundary + 2)
      boundary = buffer.indexOf('\n\n')

      const event = /^event: (.*)$/m.exec(block)?.[1]
      const data = /^data: (.*)$/m.exec(block)?.[1]
      if (!event || data === undefined) continue
      const payload = JSON.parse(data)
      if (event === 'step') handlers.onStep(payload.label)
      else if (event === 'delta') handlers.onDelta(payload.text)
      else if (event === 'reset') handlers.onReset()
      else if (event === 'final') return payload as AssistantAnswer
      else if (event === 'error') throw new ApiError(500, payload.message)
    }
  }
  throw new ApiError(500, '답변이 중간에 끊겼습니다.')
}
