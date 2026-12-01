import type { AnalysisStatus, VersionAnalysis } from '../../api/documents'

const STEP_STYLE = {
  done: {
    row: 'border-background-700/70 bg-background-800/30',
    icon: 'bg-accent-500/15 text-accent-400',
  },
  active: {
    row: 'border-primary-500/40 bg-primary-500/[0.06] shadow-glow',
    icon: 'bg-primary-500/20 text-primary-300',
  },
  failed: {
    row: 'border-red-500/40 bg-red-500/[0.06]',
    icon: 'bg-red-500/15 text-red-300',
  },
  idle: {
    row: 'border-background-800/80',
    icon: 'bg-background-700/60 text-foreground-600',
  },
}

type StepState = keyof typeof STEP_STYLE

// 백엔드 상태는 PENDING → RUNNING → COMPLETED / FAILED 넷뿐이라, 화면 단계도 그에 맞춘다
const STATUS_ORDER: Record<AnalysisStatus, number> = {
  PENDING: 1,
  RUNNING: 2,
  COMPLETED: 3,
  FAILED: 2,
}

interface AnalyzingStepProps {
  fileName: string
  compareLabel: string
  isNewDocument: boolean
  analysis: VersionAnalysis | undefined
  requestError: string
  onRetry: () => void
}

function AnalyzingStep({
  fileName,
  compareLabel,
  isNewDocument,
  analysis,
  requestError,
  onRetry,
}: AnalyzingStepProps) {
  const status = analysis?.status ?? 'PENDING'
  const failed = status === 'FAILED' || !!requestError
  const reached = STATUS_ORDER[status]

  const steps = [
    { label: '파일 업로드', detail: '원본 저장 · 승인자 지정' },
    { label: '분석 대기', detail: '분석 작업 순서를 기다리는 중' },
    {
      label: isNewDocument ? '문서 읽기' : '문서 읽기 · HEAD와 비교',
      detail: isNewDocument
        ? '문단·표 추출 (새 문서는 비교 없음)'
        : '문단·표 추출 후 HEAD와 바뀐 곳, 덮어쓰기 여부 확인',
    },
  ]

  const stateOf = (i: number): StepState => {
    if (i === 0 || i < reached) return 'done'
    if (i === reached) return failed ? 'failed' : 'active'
    return 'idle'
  }

  return (
    <section className="panel mx-auto max-w-2xl p-6 md:p-8">
      <div className="flex items-center gap-3">
        <span
          className={`flex h-10 w-10 items-center justify-center rounded-full border ${failed ? 'border-red-500/40 bg-red-500/10 text-red-300' : 'border-primary-500/40 bg-primary-500/10 text-primary-300'}`}
        >
          <i
            className={
              failed ? 'ri-error-warning-line text-lg' : 'ri-loader-4-line animate-spin text-lg'
            }
          />
        </span>
        <div className="min-w-0">
          <h2 className="text-title text-foreground-50">
            {failed ? '분석에 실패했어요' : '변경 내용을 분석하고 있어요'}
          </h2>
          <p className="mt-0.5 text-small text-foreground-500">
            {fileName} · {compareLabel}
          </p>
        </div>
      </div>

      <div className="mt-6 space-y-3">
        {steps.map((step, i) => {
          const state = stateOf(i)
          return (
            <div
              key={step.label}
              className={`flex items-start gap-3 rounded-md border px-3.5 py-3 transition ${STEP_STYLE[state].row}`}
            >
              <span
                className={`mt-0.5 flex h-5 w-5 shrink-0 items-center justify-center rounded-full ${STEP_STYLE[state].icon}`}
              >
                {state === 'done' ? (
                  <i className="ri-check-line text-body" />
                ) : state === 'active' ? (
                  <i className="ri-loader-4-line animate-spin text-body" />
                ) : state === 'failed' ? (
                  <i className="ri-close-line text-body" />
                ) : (
                  <span className="h-1.5 w-1.5 rounded-full bg-current" />
                )}
              </span>
              <div className="min-w-0 flex-1">
                <p
                  className={`text-lead ${state === 'idle' ? 'text-foreground-500' : 'text-foreground-100'}`}
                >
                  {step.label}
                </p>
                <p className="mt-0.5 text-caption text-foreground-500">{step.detail}</p>
              </div>
              {state === 'done' && <span className="text-caption text-accent-400">완료</span>}
            </div>
          )
        })}
      </div>

      {failed ? (
        <>
          <p
            role="alert"
            className="mt-5 rounded-md border border-red-500/30 bg-red-500/[0.07] px-3 py-2.5 text-small leading-relaxed text-red-200"
          >
            {requestError || analysis?.error || '문서를 읽지 못했습니다. 파일을 확인해 주세요.'}
          </p>
          <button
            type="button"
            onClick={onRetry}
            className="mt-4 flex h-9 cursor-pointer items-center gap-1.5 whitespace-nowrap rounded-md border border-background-600/80 px-4 text-body text-foreground-200 transition hover:bg-background-800/60"
          >
            <i className="ri-arrow-left-line text-body" /> 다시 제출하기
          </button>
        </>
      ) : (
        <p className="mt-5 text-caption text-foreground-500">
          보통 몇 초에서 30초 정도 걸립니다.
        </p>
      )}
    </section>
  )
}

export default AnalyzingStep
