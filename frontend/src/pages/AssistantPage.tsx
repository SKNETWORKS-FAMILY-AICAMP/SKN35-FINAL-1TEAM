import { useMutation } from '@tanstack/react-query'
import { useEffect, useRef, useState, type FormEvent } from 'react'
import { Link } from 'react-router'

import { streamAssistant, isAnswerSource, type AnswerSource, type HistoryTurn } from '../api/assistant'
import { errorMessage, isRecord } from '../api/client'
import { useCurrentUser } from '../hooks/useAuth'
import Page from '../components/Page'

interface Message {
  id: string
  role: 'user' | 'assistant'
  text: string
  sources?: AnswerSource[]
  /** 오류 안내 (앞 대화로 보내지 않는다) */
  failed?: boolean
}

const newMessageId = (prefix: 'u' | 'a') => `${prefix}-${Date.now()}`

// 앞 대화로 보내는 최근 턴 수 (서버도 3턴만 쓴다)
const HISTORY_TURNS = 3

/** 질문 → 답 짝 중 최근 몇 턴. 오류 안내는 뺀다 */
function recentHistory(messages: Message[]): HistoryTurn[] {
  const turns: HistoryTurn[] = []
  messages.forEach((message, index) => {
    const next = messages[index + 1]
    if (message.role === 'user' && next?.role === 'assistant' && !next.failed) {
      turns.push({
        question: message.text,
        answer: next.text,
        sources: (next.sources ?? []).map((source) => `${source.doc} ${source.version}`),
      })
    }
  })
  return turns.slice(-HISTORY_TURNS)
}

// 대화는 탭을 닫기 전까지 유지한다 (사용자·프로젝트별)
function loadMessages(key: string): Message[] {
  try {
    const data: unknown = JSON.parse(sessionStorage.getItem(key) ?? '[]')
    if (!Array.isArray(data)) return []
    return data.filter((message): message is Message => isRecord(message) &&
      typeof message.id === 'string' && (message.role === 'user' || message.role === 'assistant') &&
      typeof message.text === 'string' && (message.sources == null || (Array.isArray(message.sources) && message.sources.every(isAnswerSource))) &&
      (message.failed == null || typeof message.failed === 'boolean'))
  } catch {
    return []
  }
}

const SAMPLE_QUESTIONS = [
  '지난주에 바뀐 문서 알려 줘',
  '최근 변경 중 우리 팀에 영향 있는 거 있어?',
  '내가 아직 확인 안 한 거 있어?',
  '최근 승인된 문서 보여 줘',
  '우리 팀 담당 문서 최신본은?',
]
const QUICK_QUESTION_COUNT = 3

function BotAvatar({ className = '' }: { className?: string }) {
  return (
    <span
      className={`flex h-7 w-7 items-center justify-center rounded-full border border-primary-500/25 bg-primary-500/10 text-primary-300 ${className}`}
    >
      <i className="ri-brain-line text-lead" />
    </span>
  )
}

function AssistantPage() {
  const { user: me, project } = useCurrentUser()
  // 사용자·프로젝트가 바뀌면 그 대화를 새로 불러온다
  const storageKey = `assistant-chat:${me.user_id}:${project.project_id}`
  return <AssistantChat key={storageKey} storageKey={storageKey} />
}

function AssistantChat({ storageKey }: { storageKey: string }) {
  const { user: me, project } = useCurrentUser()
  const [input, setInput] = useState('')
  const [messages, setMessages] = useState<Message[]>(() => loadMessages(storageKey))

  useEffect(() => {
    try { sessionStorage.setItem(storageKey, JSON.stringify(messages)) } catch { /* 현재 화면에서 대화 유지 */ }
  }, [storageKey, messages])
  const endRef = useRef<HTMLDivElement>(null)
  const stickToBottom = useRef(true)

  const greeting: Message = {
    id: 'greeting',
    role: 'assistant',
    text: `안녕하세요, ${me.name}님. 승인된 HEAD 문서만 근거로 답합니다. 권한이 없는 문서는 검색 단계에서 제외되고, 모든 답변에 문서명·버전·구간 출처를 붙입니다.`,
  }

  // 스트리밍 중인 답: 진행 단계와 검증 전 글자. final 이 오면 messages 로 옮긴다
  const [step, setStep] = useState('')
  const [draft, setDraft] = useState('')
  const abortRef = useRef<AbortController | null>(null)

  // 화면을 떠나면 답변 생성을 멈춘다 (서버도 그래프 실행을 취소한다)
  useEffect(() => () => abortRef.current?.abort(), [])

  const ask = useMutation({
    mutationFn: (body: Parameters<typeof streamAssistant>[0]) => {
      abortRef.current = new AbortController()
      setStep('질문 이해 중')
      setDraft('')
      return streamAssistant(
        body,
        {
          onStep: setStep,
          onDelta: (text) => setDraft((prev) => prev + text),
          onReset: () => setDraft(''),
        },
        abortRef.current.signal,
      )
    },
    onSuccess: (answer) =>
      setMessages((prev) => [
        ...prev,
        {
          id: newMessageId('a'),
          role: 'assistant',
          text: answer.text,
          sources: answer.sources,
        },
      ]),
    onError: (err) => {
      if (abortRef.current?.signal.aborted) return
      setMessages((prev) => [
        ...prev,
        {
          id: newMessageId('a'),
          role: 'assistant',
          text: errorMessage(err, '답변 중 문제가 생겼습니다. 잠시 후 다시 질문해 주세요.'),
          failed: true,
        },
      ])
    },
    onSettled: () => {
      setStep('')
      setDraft('')
    },
  })

  useEffect(() => {
    if (stickToBottom.current) endRef.current?.scrollIntoView({ behavior: 'instant', block: 'end' })
  }, [messages, ask.isPending, draft])

  const send = (question: string, previous = messages) => {
    const q = question.trim()
    if (!q || ask.isPending) return
    stickToBottom.current = true
    setInput('')
    setMessages([...previous, { id: newMessageId('u'), role: 'user', text: q }])
    ask.mutate({ question: q, project_id: project.project_id, history: recentHistory(previous) })
  }

  // 마지막 질문이 실패했으면 그 질문과 오류 안내를 지우고 같은 질문을 다시 보낸다
  const failedQuestion = messages.at(-1)?.failed ? messages.at(-2) : undefined
  const retry = () => {
    if (failedQuestion?.role === 'user') send(failedQuestion.text, messages.slice(0, -2))
  }

  const startNewChat = () => {
    if (ask.isPending) return
    setMessages([])
    setInput('')
  }

  const handleSubmit = (e: FormEvent) => {
    e.preventDefault()
    send(input)
  }

  return (
    <Page title="AI 어시스턴트">
      <div className="grid grid-cols-1 gap-4 xl:grid-cols-[minmax(0,1fr)_300px]">
        <section className="panel flex h-[calc(100vh-290px)] min-h-[520px] flex-col overflow-hidden">
          <div className="flex items-center justify-between border-b border-background-700/60 px-4 py-2.5">
            <div className="flex items-center gap-2">
              <span className="flex h-6 w-6 items-center justify-center rounded-sm text-primary-300">
                <i className="ri-sparkling-2-line text-lead" />
              </span>
              <p className="text-body text-foreground-200">AI 어시스턴트</p>
            </div>
            {/* 앞 대화를 지우고 새로 묻는다 (후속 질문 해석에 쓰는 대화도 함께 지워진다) */}
            <button
              type="button"
              onClick={startNewChat}
              disabled={ask.isPending || messages.length === 0}
              className="flex items-center gap-1 rounded-md px-2 py-1 text-caption text-foreground-400 hover:bg-background-800 hover:text-foreground-200 disabled:opacity-40 disabled:hover:bg-transparent"
            >
              <i className="ri-add-line text-body" />새 대화
            </button>
          </div>

          <div className="flex-1 space-y-4 overflow-y-auto px-4 py-4" onScroll={(e) => {
            const el = e.currentTarget
            stickToBottom.current = el.scrollHeight - el.scrollTop - el.clientHeight < 80
          }}>
            {[greeting, ...messages].map((message) =>
              message.role === 'assistant' ? (
                <div key={message.id} className="flex gap-2.5">
                  <BotAvatar className="shrink-0" />
                  <div className="min-w-0 max-w-[92%]">
                    <p className="whitespace-pre-line rounded-lg rounded-tl-sm border border-background-700/70 bg-background-800/50 px-3.5 py-3 text-body leading-[1.75] text-foreground-200">
                      {message.text}
                    </p>
                    {message.failed && message === messages.at(-1) && failedQuestion?.role === 'user' && (
                      <button
                        type="button"
                        onClick={retry}
                        disabled={ask.isPending}
                        className="mt-2 flex h-8 cursor-pointer items-center gap-1.5 rounded-md border border-background-600/80 px-3 text-small text-foreground-200 transition hover:border-background-500 hover:text-foreground-50 disabled:opacity-60"
                      >
                        <i className="ri-refresh-line text-body" aria-hidden /> 다시 시도
                      </button>
                    )}
                    {!!message.sources?.length && (
                      <div className="mt-2 space-y-1.5">
                        <p className="text-caption uppercase tracking-[0.16em] text-foreground-600">
                          출처
                        </p>
                        {message.sources.map((source, index) => {
                          const key = `${index}-${source.doc}-${source.version}-${source.section}`
                          const path = source.version_id ? `/versions/${source.version_id}` :
                            source.document_id ? `/documents/${source.document_id}` : null
                          const className = 'flex flex-wrap items-center gap-1.5 rounded-md border border-background-700/70 bg-background-900/60 px-2.5 py-1.5'
                          const content = (
                            <>
                              {/* 답변 속 [n]과 같은 번호 */}
                              <span className="text-caption tabular-nums text-primary-300">
                                [{index + 1}]
                              </span>
                              <i className="ri-file-text-line text-body text-primary-400" />
                              <span className="text-small text-foreground-200">{source.doc}</span>
                              <span className="rounded-sm px-1.5 py-0.5 text-caption text-primary-300">
                                {source.version}
                              </span>
                              <span className="text-caption text-foreground-500">
                                {source.section}
                              </span>
                            </>
                          )
                          return path ? (
                            <Link key={key} to={path} className={`${className} transition hover:border-primary-500/50 hover:bg-background-800/60 focus-visible:outline-2 focus-visible:outline-primary-400`}>
                              {content}
                              <i className="ri-arrow-right-up-line ml-auto text-body text-primary-300" aria-hidden />
                            </Link>
                          ) : <div key={key} className={className}>{content}</div>
                        })}
                      </div>
                    )}
                  </div>
                </div>
              ) : (
                <div key={message.id} className="flex justify-end gap-2.5">
                  <p className="max-w-[80%] rounded-lg rounded-tr-sm border border-primary-500/25 bg-primary-500/10 px-3.5 py-2.5 text-body leading-relaxed text-foreground-100">
                    {message.text}
                  </p>
                  <span className="flex h-7 w-7 shrink-0 items-center justify-center rounded-full border border-background-600 bg-background-800 text-caption text-foreground-300">
                    {me.name.slice(0, 1)}
                  </span>
                </div>
              ),
            )}

            {ask.isPending && (
              <div className="flex gap-2.5">
                <BotAvatar className="shrink-0" />
                <div className="min-w-0 max-w-[92%]">
                  {draft && (
                    // 검증 전 글자: 근거 확인이 끝나면 확정 답(출처 번호 정리·출처 카드)으로 바뀐다
                    <p className="whitespace-pre-line rounded-lg rounded-tl-sm border border-dashed border-background-700/70 bg-background-800/30 px-3.5 py-3 text-body leading-[1.75] text-foreground-500">
                      {draft}
                    </p>
                  )}
                  <span
                    className={`flex items-center gap-2 text-caption text-foreground-500 ${draft ? 'mt-1.5' : 'rounded-lg border border-background-700/70 bg-background-800/50 px-3 py-2.5'}`}
                  >
                    <span className="flex items-center gap-1">
                      {[0, 1, 2].map((i) => (
                        <span
                          key={i}
                          className="h-1.5 w-1.5 animate-pulse-dot rounded-full bg-primary-400"
                          style={{ animationDelay: `${i * 160}ms` }}
                        />
                      ))}
                    </span>
                    {draft ? `검증 전 · ${step}` : step}
                  </span>
                </div>
              </div>
            )}
            <div ref={endRef} />
          </div>

          <div className="border-t border-background-700/60 p-3">
            <div className="mb-2 flex flex-wrap gap-1.5">
              {SAMPLE_QUESTIONS.slice(0, QUICK_QUESTION_COUNT).map((q) => (
                <button
                  key={q}
                  type="button"
                  onClick={() => send(q)}
                  className="cursor-pointer whitespace-nowrap rounded-full border border-background-600/70 px-2.5 py-1 text-caption text-foreground-400 transition hover:border-primary-500/40 hover:text-primary-200"
                >
                  {q}
                </button>
              ))}
            </div>
            <form onSubmit={handleSubmit} className="flex items-center gap-2">
              <input
                value={input}
                onChange={(e) => setInput(e.target.value)}
                placeholder="HEAD 문서에 대해 물어보세요 (예: 현재 무료배송 기준은?)"
                className="h-10 flex-1 rounded-md border border-background-600/70 bg-background-800/50 px-3 text-body text-foreground-100 outline-none transition placeholder:text-foreground-600 focus:border-primary-500/60"
              />
              <button
                type="submit"
                disabled={!input.trim() || ask.isPending}
                aria-label="질문 보내기"
                className="flex h-10 w-10 shrink-0 cursor-pointer items-center justify-center rounded-md bg-primary-500 text-background-950 transition hover:bg-primary-400 disabled:cursor-not-allowed disabled:opacity-40"
              >
                <i className="ri-arrow-up-line text-subtitle" />
              </button>
            </form>
          </div>
        </section>

        <aside className="space-y-3">
          <div className="panel p-4">
            <h2 className="text-subtitle font-semibold text-foreground-50">질문 예시</h2>
            <div className="mt-2.5 space-y-1.5">
              {SAMPLE_QUESTIONS.map((q) => (
                <button
                  key={q}
                  type="button"
                  onClick={() => send(q)}
                  className="flex w-full cursor-pointer items-center justify-between gap-2 rounded-sm border border-background-700/70 px-2.5 py-2 text-left text-small text-foreground-300 transition hover:border-primary-500/40 hover:text-primary-200"
                >
                  <span className="truncate">{q}</span>
                  <i className="ri-arrow-right-up-line shrink-0 text-small" />
                </button>
              ))}
            </div>
          </div>

          <Link
            to="/connections"
            className="panel flex items-center gap-2.5 p-4 text-small text-foreground-300 transition hover:text-primary-200"
          >
            <i className="ri-plug-2-line text-body text-foreground-400" aria-hidden />
            <span className="flex-1">Claude·ChatGPT에서도 쓰기</span>
            <i className="ri-arrow-right-line" aria-hidden />
          </Link>
        </aside>
      </div>
    </Page>
  )
}

export default AssistantPage
