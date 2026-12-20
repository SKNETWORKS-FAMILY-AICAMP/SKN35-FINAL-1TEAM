import { useEffect, useLayoutEffect, useRef, useState } from 'react'

import type { ParagraphDiff, VersionAnalysis } from '../../api/documents'
import type {
  ApprovalMode,
  ApprovalRequestBody,
  ImpactCandidate,
  ImpactJudgeError,
  ImpactSuggestion,
} from '../../api/submissions'
import AnalysisNotices from '../../components/AnalysisNotices'
import Badge from '../../components/Badge'
import { Skeleton } from '../../components/QueryState'
import ChangeList, { ChangeStats } from '../../components/ChangeList'

// AI 확신 = AI가 고른 판단(영향 있음/없음)을 얼마나 확신하는지. 영향의 크기가 아니다
const CONFIDENCE_CLASS: Record<NonNullable<ImpactCandidate['confidence']>, string> = {
  높음: 'border-accent-500/25 text-accent-300',
  보통: 'border-amber-400/25 text-amber-300',
  낮음: 'border-background-600/70 bg-background-700/60 text-foreground-400',
}

const CONFIDENCE_RANK: Record<NonNullable<ImpactCandidate['confidence']> | 'none', number> = {
  높음: 0,
  보통: 1,
  낮음: 2,
  none: 3,
}

const SUMMARY_MAX = 500
const EMPTY_META: ParagraphDiff[] = []

// 판정 근거. 2줄을 넘으면 말줄임하고 그때만 '더 보기/접기'를 보여 준다.
// 버튼은 행(체크 영역) 안에 있으므로 눌러도 체크가 바뀌지 않게 클릭 전파를 막는다
function TeamReason({ text }: { text: string }) {
  const ref = useRef<HTMLSpanElement>(null)
  const [expanded, setExpanded] = useState(false)
  const [overflowing, setOverflowing] = useState(false)

  useLayoutEffect(() => {
    const el = ref.current
    if (!el || expanded) return
    const measure = () => setOverflowing(el.scrollHeight > el.clientHeight + 1)
    measure()
    if (typeof ResizeObserver === 'undefined') return
    const observer = new ResizeObserver(measure)
    observer.observe(el)
    return () => observer.disconnect()
  }, [text, expanded])

  return (
    <span className="mt-1 block">
      <span
        ref={ref}
        className={`text-small leading-relaxed text-foreground-500 ${expanded ? 'block' : 'line-clamp-2'}`}
      >
        {text}
      </span>
      {(overflowing || expanded) && (
        <button
          type="button"
          aria-expanded={expanded}
          onClick={(e) => {
            e.stopPropagation()
            setExpanded((open) => !open)
          }}
          className="mt-0.5 cursor-pointer text-caption text-primary-300 underline-offset-2 transition hover:text-primary-200 hover:underline"
        >
          {expanded ? '접기' : '더 보기'}
        </button>
      )}
    </span>
  )
}

// 영향 팀 판정(LLM, 보통 ~30초) 대기 화면. 실제 진행률이 없어 퍼센트 막대 대신 경과 시간과 팀 줄 자리 표시를 보여 준다
function TeamsLoading() {
  const [elapsed, setElapsed] = useState(0)
  useEffect(() => {
    const timer = setInterval(() => setElapsed((s) => s + 1), 1000)
    return () => clearInterval(timer)
  }, [])
  const slow = elapsed >= 60
  return (
    <div
      role="status"
      aria-live="polite"
      className="mt-4 overflow-hidden rounded-md border border-primary-500/25 bg-primary-500/[0.05]"
    >
      <div className="flex items-center gap-3 px-4 py-3.5">
        <span className="flex h-9 w-9 shrink-0 items-center justify-center rounded-full bg-primary-500/15 text-primary-300">
          <i className="ri-loader-4-line animate-spin text-lead" />
        </span>
        <div className="min-w-0 flex-1">
          <p className="text-body font-medium text-foreground-50">AI가 영향 팀을 판정하고 있어요</p>
          <p className="mt-0.5 text-small text-foreground-400">
            {slow
              ? '평소보다 오래 걸리고 있어요. 이 화면을 닫지 말고 잠시만 기다려 주세요.'
              : '보통 30초 안팎 걸립니다. 그동안 변경 내용을 확인하세요.'}
          </p>
        </div>
        <span className="shrink-0 text-small tabular-nums text-foreground-400">{elapsed}초</span>
      </div>
      <ul aria-hidden className="divide-y divide-background-700/50 border-t border-primary-500/15">
        {['w-1/2', 'w-2/5', 'w-[45%]'].map((w) => (
          <li key={w} className="flex items-start gap-3 px-4 py-3">
            <Skeleton className="mt-0.5 h-4 w-4 rounded-sm" />
            <div className="flex-1 space-y-2">
              <Skeleton className={`h-3.5 ${w}`} />
              <Skeleton className="h-3 w-4/5" />
            </div>
          </li>
        ))}
      </ul>
    </div>
  )
}

interface ReviewStepProps {
  analysis: VersionAnalysis
  isNewDocument: boolean
  teamPrivate: boolean
  impact: ImpactSuggestion | undefined
  impactError: boolean
  approvalMode: ApprovalMode
  approverName: string
  submitting: boolean
  submitError: string
  onBack: () => void
  onRetryImpact: () => void
  retryingJudge: boolean
  retryJudgeError: string
  onRetryJudge: () => void
  onRequestApproval: (body: ApprovalRequestBody) => void
}

// AI 판정이 실패했을 때. '모두 영향 있음'으로 채우지 않고 실패를 알린 뒤 다시 시도하거나 직접 고르게 한다
function JudgeFailedNotice({
  error,
  retrying,
  retryError,
  onRetry,
}: {
  error: ImpactJudgeError
  retrying: boolean
  retryError: string
  onRetry: () => void
}) {
  const notConfigured = error === 'not_configured'
  return (
    <div
      role="alert"
      className="mt-3 rounded-md border border-amber-400/30 bg-amber-400/[0.07] px-3.5 py-3"
    >
      <div className="flex items-start gap-2.5">
        <i className="ri-error-warning-line mt-px text-lead text-amber-300" />
        <div className="min-w-0 flex-1">
          <p className="text-body font-medium text-amber-100">
            {notConfigured
              ? 'AI 영향 팀 판정을 사용할 수 없습니다'
              : 'AI가 영향 팀을 판정하지 못했습니다'}
          </p>
          <p className="mt-0.5 text-small leading-relaxed text-amber-200/90">
            {notConfigured
              ? '판정 서비스가 설정되지 않았습니다. 알림 보낼 팀을 아래에서 직접 선택해 주세요.'
              : '다시 시도하거나, 알림 보낼 팀을 아래에서 직접 선택해 주세요.'}
          </p>
          {retryError && <p className="mt-1.5 text-caption text-red-300">{retryError}</p>}
        </div>
        {!notConfigured && (
          <button
            type="button"
            onClick={onRetry}
            disabled={retrying}
            className="flex h-8 shrink-0 cursor-pointer items-center gap-1.5 whitespace-nowrap rounded-md border border-amber-300/40 px-2.5 text-small text-amber-100 transition hover:bg-amber-400/10 disabled:cursor-default disabled:opacity-60"
          >
            <i className={`ri-refresh-line text-body ${retrying ? 'animate-spin' : ''}`} />
            다시 시도
          </button>
        )}
      </div>
    </div>
  )
}

function SummaryEditor({ value, onChange }: { value: string; onChange: (value: string) => void }) {
  return (
    <>
      <label className="mt-3 block">
        <span className="mb-1 block text-caption text-foreground-500">요약 직접 작성</span>
        <textarea value={value} onChange={(e) => onChange(e.target.value)} maxLength={SUMMARY_MAX} rows={3}
          placeholder="요약을 직접 작성할 수 있어요 (선택)"
          className="w-full resize-none rounded-md border border-background-600/70 bg-background-800/50 px-3 py-2 text-small leading-relaxed text-foreground-100 outline-none transition placeholder:text-foreground-600 focus:border-primary-500/60" />
      </label>
      <p className="mt-1 text-right text-caption text-foreground-600">{value.length} / {SUMMARY_MAX}</p>
    </>
  )
}

function ReviewStep({
  analysis,
  isNewDocument,
  teamPrivate,
  impact,
  impactError,
  approvalMode,
  approverName,
  submitting,
  submitError,
  onBack,
  onRetryImpact,
  retryingJudge,
  retryJudgeError,
  onRetryJudge,
  onRequestApproval,
}: ReviewStepProps) {
  // 사용자가 체크를 바꾸기 전까지는 AI 판정 결과를 그대로 쓴다
  const [editedTeams, setEditedTeams] = useState<ImpactCandidate[] | null>(null)
  const [addOpen, setAddOpen] = useState(false)
  // 판정 실패 + 팀 0개로 보낼 때 '영향 팀 없음'을 직접 확인했는지 (서버도 같은 조건으로 거절)
  const [confirmNoImpact, setConfirmNoImpact] = useState(false)
  const [summaryOverride, setSummaryOverride] = useState('')

  const summaryPending = !impact || !impact.summaryReady
  // 요약 작업이 끝났는데 문장이 없으면 (검증 실패 등) 바뀐 문단 원문을 대신 보여 준다
  const summaryMissing = impact != null && impact.summaryReady && impact.summary.length === 0
  const teamsPending = !teamPrivate && impact != null && !impact.teamsReady
  const teams = teamPrivate ? [] : (editedTeams ?? impact?.impactTeams ?? [])
  const rows = analysis.changes
  // 표지·개정 이력 변경 (작성자·문서 버전 등). 판정·요약에는 안 쓰지만 제출자가 보도록 따로 보여 준다
  const meta = analysis.view?.meta ?? EMPTY_META

  const included = teams.filter((t) => t.checked)
  const excluded = teams.filter((t) => !t.checked)
  const judgeError = !teamPrivate && impact?.teamsReady ? (impact.teamsError ?? null) : null
  // AI 판단(영향 있음/없음)은 체크와 따로 본다. 체크는 제출자가 바꿀 수 있어서 판정 원본(impact.impactTeams)을 기준으로 한다.
  // 판정 실패면 AI 판단이 없다 (undefined)
  const aiAffected = new Map(
    judgeError ? [] : (impact?.impactTeams ?? []).map((t) => [t.name, t.checked] as const),
  )
  // 화면 순서: AI 판단 영향 있음 → 없음, 그 안에서 AI 확신 높음 → 보통 → 낮음. 같으면 판정 순서를 유지한다
  const aiRank = (name: string) => (aiAffected.get(name) === false ? 1 : 0)
  const sortedTeams = [...teams].sort(
    (a, b) =>
      aiRank(a.name) - aiRank(b.name) ||
      CONFIDENCE_RANK[a.confidence ?? 'none'] - CONFIDENCE_RANK[b.confidence ?? 'none'],
  )
  const needsNoImpactConfirm =
    approvalMode !== 'minor' && judgeError != null && included.length === 0

  // 판정·요약이 끝나기 전에 보내면 영향 팀 0개·빈 요약으로 확정된다 (서버도 같은 조건으로 거절).
  // 경미한 변경은 팀·요약을 쓰지 않는다. 요약은 직접 작성했으면 기다리지 않는다
  const waitReason =
    approvalMode === 'minor' || !impact
      ? ''
      : teamsPending
        ? '영향 팀 판정이 끝나면 보낼 수 있어요'
        : summaryPending && !summaryOverride.trim()
          ? '요약이 만들어지면 보낼 수 있어요'
          : ''
  const blockedReason =
    needsNoImpactConfirm && !confirmNoImpact
      ? '알림 보낼 팀을 선택하거나 영향 팀 없음을 확인해 주세요'
      : ''

  const retryJudge = () => {
    // 다시 판정하면 새 결과를 써야 하므로 직접 바꾼 체크는 버린다
    setEditedTeams(null)
    setConfirmNoImpact(false)
    onRetryJudge()
  }

  // 기다리던 판정이 막 끝났으면 팀 목록을 2초간 강조해 시선을 옮긴다
  const [justJudged, setJustJudged] = useState(false)
  const [wasWaiting, setWasWaiting] = useState(false)
  const waitingTeams = !impact || teamsPending
  if (waitingTeams && !wasWaiting) setWasWaiting(true)
  if (!waitingTeams && wasWaiting) {
    setWasWaiting(false)
    if (teams.length > 0) setJustJudged(true)
  }
  useEffect(() => {
    if (!justJudged) return
    const timer = setTimeout(() => setJustJudged(false), 2000)
    return () => clearTimeout(timer)
  }, [justJudged])

  const setChecked = (name: string, checked: boolean) => {
    if (submitting || retryingJudge) return
    setConfirmNoImpact(false)
    setEditedTeams(teams.map((t) => (t.name === name ? { ...t, checked } : t)))
  }

  return (
    <fieldset disabled={submitting || retryingJudge} className="min-w-0 space-y-4">
      <div className="grid grid-cols-1 gap-4 xl:grid-cols-[minmax(0,1fr)_380px]">
        <section className="space-y-3">
          {analysis.overwrite && (
            <div
              role="alert"
              className="panel flex items-start gap-2.5 border-amber-400/30 bg-amber-400/[0.07] p-4"
            >
              <i className="ri-error-warning-line mt-0.5 text-subtitle text-amber-300" />
              <div>
                <p className="text-lead font-medium text-amber-100">HEAD 덮어쓰기 경고</p>
                <p className="mt-0.5 text-small leading-relaxed text-amber-200">
                  {analysis.overwrite.message}. 최신 HEAD를 받아 다시 고친 뒤 제출하는 것을
                  권장합니다.
                </p>
              </div>
            </div>
          )}

          <AnalysisNotices pii={analysis.pii} warnings={analysis.warnings} audience="submitter" />

          <div className="panel overflow-hidden">
            <div className="flex flex-wrap items-center justify-between gap-2 px-5 py-4">
              <h2 className="text-subtitle font-semibold text-foreground-50">변경 내용 확인</h2>
              {!isNewDocument && rows.length > 0 && <ChangeStats rows={rows} />}
            </div>
            {isNewDocument ? (
              <p className="border-t border-background-700/60 px-5 py-4 text-small text-foreground-400">
                새 문서라 HEAD와 비교하지 않습니다. 승인되면 이 파일이 HEAD v1이 됩니다.
              </p>
            ) : rows.length === 0 && meta.length === 0 ? (
              <p className="border-t border-background-700/60 px-5 py-4 text-small text-foreground-400">
                HEAD와 내용이 같습니다. 바뀐 곳이 없습니다.
              </p>
            ) : (
              <ChangeList rows={rows} meta={meta} />
            )}
            {analysis.parser && (
              <p className="px-5 py-2.5 text-caption text-foreground-600">
                문서 읽기: {analysis.parser.name} {analysis.parser.version}
              </p>
            )}
          </div>

          {teamPrivate && impactError && !impact && <div role="alert" className="panel p-4 text-small text-red-300">
            요약을 불러오지 못했습니다. <button type="button" onClick={onRetryImpact} className="text-primary-300 underline">다시 불러오기</button>
          </div>}
          {!teamPrivate && <div className="panel p-4 md:p-5">
            <h2 className="text-subtitle font-semibold text-foreground-50">영향 팀 확인</h2>
            {judgeError && (
              <JudgeFailedNotice
                error={judgeError}
                retrying={retryingJudge}
                retryError={retryJudgeError}
                onRetry={retryJudge}
              />
            )}
            {impactError && !impact ? (
              <p className="mt-3 flex items-center gap-1.5 text-small text-red-300">
                <i className="ri-error-warning-line text-body" />
                영향 팀 판정 결과를 불러오지 못했습니다.
                <button
                  type="button"
                  onClick={onRetryImpact}
                  className="cursor-pointer text-primary-300 underline-offset-2 transition hover:text-primary-200 hover:underline"
                >
                  다시 불러오기
                </button>
              </p>
            ) : (
              (!impact || (teamsPending && teams.length === 0)) && <TeamsLoading />
            )}
            <ul
              className={`mt-3 space-y-2 rounded-md transition-shadow duration-700 ${justJudged ? 'shadow-[0_0_0_1px_var(--color-primary-400),0_0_24px_-6px_var(--color-primary-500)]' : ''}`}
            >
              {sortedTeams.map((team) => (
                <li key={team.name}>
                  {/* 행 전체가 체크 영역이다 (체크 해제 = 알림 제외). 키보드는 체크박스 버튼으로 바꾼다.
                      행을 버튼으로 두면 안에 '더 보기' 버튼을 넣을 수 없어 div로 둔다 */}
                  <div
                    onClick={() => setChecked(team.name, !team.checked)}
                    className={`flex w-full cursor-pointer items-start gap-2.5 rounded-md border p-3 text-left transition ${team.checked ? 'border-primary-500/30 bg-primary-500/[0.05] hover:border-primary-500/50' : 'border-background-700/70 bg-background-800/20 opacity-85 hover:border-background-500 hover:opacity-100'}`}
                  >
                    <button
                      type="button"
                      role="checkbox"
                      aria-checked={team.checked}
                      aria-label={`${team.name} 알림 대상`}
                      onClick={(e) => {
                        e.stopPropagation()
                        setChecked(team.name, !team.checked)
                      }}
                      className={`mt-0.5 flex h-4 w-4 shrink-0 cursor-pointer items-center justify-center rounded-sm border transition ${team.checked ? 'border-primary-400 bg-primary-400 text-background-950' : 'border-background-500 text-transparent'}`}
                    >
                      <i className="ri-check-line text-small" />
                    </button>
                    <span className="block min-w-0 flex-1">
                      <span className="flex flex-wrap items-center gap-1.5">
                        <span className="text-lead text-foreground-100">{team.name}</span>
                        {aiAffected.has(team.name) && (
                          <span
                            className={`rounded-sm border px-1.5 py-0.5 text-caption ${aiAffected.get(team.name) ? 'border-primary-500/30 bg-primary-500/10 text-primary-200' : 'border-background-600/70 text-foreground-400'}`}
                          >
                            {aiAffected.get(team.name) ? '영향 있음' : '영향 없음'}
                          </span>
                        )}
                        {team.confidence && aiAffected.has(team.name) && (
                          <span
                            title="AI가 영향 있음/없음 판단을 얼마나 확신하는지입니다"
                            className={`rounded-sm border px-1.5 py-0.5 text-caption ${CONFIDENCE_CLASS[team.confidence]}`}
                          >
                            AI 확신 {team.confidence}
                          </span>
                        )}
                      </span>
                      {team.reason && <TeamReason text={team.reason} />}
                    </span>
                  </div>
                </li>
              ))}
            </ul>

            <div className="mt-3 flex flex-wrap items-center gap-2">
              <div className="relative">
                <button
                  type="button"
                  onClick={() => setAddOpen((open) => !open)}
                  className="flex h-8 cursor-pointer items-center gap-1.5 whitespace-nowrap rounded-md border border-background-600/80 px-2.5 text-small text-foreground-300 transition hover:border-primary-500/40 hover:text-primary-200"
                >
                  <i className="ri-add-line text-body" /> 팀 추가
                </button>
                {addOpen && (
                  <div className="absolute left-0 top-9 z-20 w-[220px] rounded-md border border-background-600/80 bg-background-900 p-1 shadow-panel">
                    {excluded.length === 0 ? (
                      <p className="px-2.5 py-2 text-small text-foreground-500">
                        모든 팀이 이미 포함되어 있습니다.
                      </p>
                    ) : (
                      excluded.map((team) => (
                        <button
                          key={team.name}
                          type="button"
                          onClick={() => {
                            setChecked(team.name, true)
                            setAddOpen(false)
                          }}
                          className="flex w-full cursor-pointer items-center justify-between rounded-sm px-2.5 py-2 text-small text-foreground-300 transition hover:bg-background-700/70 hover:text-foreground-50"
                        >
                          {team.name}
                          <i className="ri-add-line text-body" />
                        </button>
                      ))
                    )}
                  </div>
                )}
              </div>
              <span className="ml-auto text-caption text-foreground-500">
                알림 대상 {included.length}팀
              </span>
            </div>
            {needsNoImpactConfirm && (
              <label className="mt-3 flex cursor-pointer items-start gap-2 rounded-md border border-background-700/70 bg-background-800/30 px-3 py-2.5 text-small text-foreground-300">
                <input
                  type="checkbox"
                  checked={confirmNoImpact}
                  onChange={(e) => setConfirmNoImpact(e.target.checked)}
                  className="mt-0.5 h-4 w-4 cursor-pointer accent-primary-400"
                />
                <span>영향 받는 팀이 없습니다. 다른 팀에 알림을 보내지 않고 진행합니다.</span>
              </label>
            )}
          </div>}
        </section>

        <aside className="space-y-3">
          {summaryPending ? (
            <div className="panel p-4">
              <div className="flex items-center justify-between">
                <h2 className="text-subtitle font-semibold text-foreground-50">3줄 요약</h2>
                <Badge icon="ri-time-line">준비 중</Badge>
              </div>
              <p className="mt-3 rounded-md border border-background-700/70 bg-background-800/30 px-3 py-2.5 text-small leading-relaxed text-foreground-400">
                {impactError && !impact ? '요약을 불러오지 못했습니다.' : 'AI가 요약을 만들고 있어요.'}
              </p>
              <SummaryEditor value={summaryOverride} onChange={setSummaryOverride} />
            </div>
          ) : !summaryMissing ? (
            <div className="panel p-4">
              <div className="flex items-center justify-between">
                <h2 className="text-subtitle font-semibold text-foreground-50">AI 3줄 요약</h2>
              </div>
              <ol className="mt-3 space-y-2">
                {(impact?.summary ?? []).map((line, i) => (
                  <li
                    key={line}
                    className="flex gap-2 text-small leading-relaxed text-foreground-300"
                  >
                    <span className="flex h-5 w-5 shrink-0 items-center justify-center rounded-full bg-background-700/80 text-caption text-foreground-400">
                      {i + 1}
                    </span>
                    {line}
                  </li>
                ))}
              </ol>
              {summaryOverride && <SummaryEditor value={summaryOverride} onChange={setSummaryOverride} />}
              <p className="mt-3 border-t border-background-700/60 pt-2.5 text-caption text-foreground-600">
                {summaryOverride.trim() ? '직접 작성한 요약이 알림에 쓰입니다.' : '승인되면 이 문구가 그대로 알림에 쓰입니다.'}
              </p>
            </div>
          ) : (
            <div className="panel border-amber-400/25 p-4">
              <div className="flex items-center justify-between">
                <h2 className="text-subtitle font-semibold text-foreground-50">3줄 요약</h2>
                <Badge tone="warning" icon="ri-error-warning-line">
                  요약 없음
                </Badge>
              </div>
              <p className="mt-3 text-small leading-relaxed text-foreground-400">
                AI 요약을 만들지 못했습니다. 직접 작성하지 않으면 바뀐 문단 원문이 알림에 그대로
                전달됩니다.
              </p>
              <SummaryEditor value={summaryOverride} onChange={setSummaryOverride} />
            </div>
          )}

          <div className="panel p-4">
            {summaryPending && !impactError && approvalMode !== 'minor' ? (
              <p className="mb-2 flex items-start gap-1.5 rounded-md border border-background-700/70 bg-background-800/40 px-2.5 py-2 text-caption leading-relaxed text-foreground-500">
                <i className="ri-information-line mt-px text-body text-primary-400" />
                요약을 만드는 중입니다. 기다리거나 직접 작성하면 보낼 수 있어요.
              </p>
            ) : null}
            {!waitReason && blockedReason && (
              <p className="mb-2 flex items-start gap-1.5 rounded-md border border-amber-400/25 bg-amber-400/[0.06] px-2.5 py-2 text-caption leading-relaxed text-amber-200">
                <i className="ri-error-warning-line mt-px text-body text-amber-300" />
                {blockedReason}
              </p>
            )}
            <button
              type="button"
              disabled={submitting || retryingJudge || (!impact && approvalMode !== 'minor') || waitReason !== '' || blockedReason !== ''}
              onClick={() =>
                onRequestApproval({
                  teams: included.map((t) => t.name),
                  // 서버 필수 필드라 빈 값으로 보낸다 (제외 사유는 저장되지 않아 입력란을 없앰)
                  excludeReason: '',
                  summaryOverride,
                  confirmNoImpact: needsNoImpactConfirm && confirmNoImpact,
                })
              }
              className="h-9 w-full cursor-pointer whitespace-nowrap rounded-md bg-primary-500 text-body font-semibold text-background-950 shadow-glow transition hover:bg-primary-400 disabled:cursor-default disabled:opacity-60"
            >
              {waitReason ? (
                <span className="flex items-center justify-center gap-1.5">
                  <i className="ri-loader-4-line animate-spin" /> {waitReason}
                </span>
              ) : approvalMode === 'minor' ? (
                '경미한 변경으로 바로 반영'
              ) : approvalMode === 'self' ? (
                '본인 승인으로 반영'
              ) : approvalMode === 'skip' ? (
                'HEAD에 바로 반영'
              ) : (
                '승인 요청 보내기'
              )}
            </button>
            {submitError && (
              <p role="alert" className="mt-2 text-caption text-red-300">
                {submitError}
              </p>
            )}
            <p className="mt-2 text-caption leading-relaxed text-foreground-600">
              {approvalMode === 'minor'
                ? `${analysis.minor?.reason ?? ''} 승인과 영향 팀 알림 없이 반영되고 "자동 반영(경미)"로 기록됩니다.`
                : approvalMode === 'self'
                  ? '본인 승인: PM·PL은 자기 문서를 바로 승인합니다. 감사 로그에 "자기 승인"으로 남습니다.'
                  : approvalMode === 'skip'
                    ? teamPrivate
                      ? '승인 생략 문서라 바로 반영되며 소유 팀에 알림이 갑니다.'
                      : '승인 생략 문서라 승인 없이 반영됩니다. 영향 팀 알림은 똑같이 갑니다.'
                    : `승인자: ${approverName}. 제출 뒤에도 승인권자를 바꾸거나 제출을 취소할 수 있습니다.`}
            </p>
            <button
              type="button"
              disabled={submitting || retryingJudge}
              onClick={onBack}
              className="mt-2 w-full cursor-pointer text-caption text-foreground-500 transition hover:text-foreground-100"
            >
              이전 단계로
            </button>
          </div>
        </aside>
      </div>
    </fieldset>
  )
}

export default ReviewStep
