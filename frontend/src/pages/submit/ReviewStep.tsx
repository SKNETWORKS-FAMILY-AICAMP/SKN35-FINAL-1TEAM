import { useState } from 'react'

import type { ChangeRow, VersionAnalysis } from '../../api/documents'
import type {
  ApprovalMode,
  ApprovalRequestBody,
  ImpactCandidate,
  ImpactSuggestion,
} from '../../api/submissions'
import AnalysisNotices, { MaskedText } from '../../components/AnalysisNotices'
import Badge from '../../components/Badge'

type SummaryScenario = 'verified' | 'failed'

const SCENARIOS: { key: SummaryScenario; label: string }[] = [
  { key: 'verified', label: '요약 검증 통과' },
  { key: 'failed', label: '요약 검증 실패' },
]

const CONFIDENCE_CLASS: Record<ImpactCandidate['confidence'], string> = {
  높음: 'text-accent-300',
  보통: 'text-amber-300',
  낮음: 'bg-background-700/70 text-foreground-400',
}

const SUMMARY_MAX = 500

// "수정 (표현 수정)" 처럼 뒤에 붙는 말을 떼고 앞 낱말만 본다
const changeKind = (row: ChangeRow) => row.유형.split(' ')[0]

const squash = (text: string) => text.normalize('NFC').replace(/\s+/g, ' ').trim()

// 표의 행 이름(첫 열)이 바뀌면 그 행의 칸을 모두 내려 준다. 그중 값이 그대로인 칸
// (예: '구매팀장 전결 → 구매팀장 전결')은 바뀐 줄로 세지 않고 흐리게 보여 준다.
const isSameValue = (row: ChangeRow) =>
  Boolean(row.항목) &&
  (changeKind(row) === '수정' || changeKind(row) === '이동') &&
  squash(row['이전 값']) === squash(row['이후 값'])

function diffRowClass(row: ChangeRow) {
  if (isSameValue(row)) return 'diff-row diff-same'
  const kind = changeKind(row)
  if (kind === '추가') return 'diff-row diff-added'
  if (kind === '삭제') return 'diff-row diff-removed'
  return 'diff-row diff-modified'
}

function ChangeRows({ rows, compact }: { rows: ChangeRow[]; compact?: boolean }) {
  const oldText = compact ? 'text-small' : 'text-body'
  const newText = compact ? 'text-small' : 'text-lead'

  return (
    <ul className="mt-3 space-y-2">
      {rows.map((row, i) => {
        const kind = changeKind(row)
        if (isSameValue(row)) {
          return (
            <li key={`${row.위치}-${row.항목}-${i}`} className={diffRowClass(row)}>
              <p className="flex flex-wrap items-center gap-x-1.5 text-caption text-foreground-500">
                <span className="font-medium text-foreground-400">값 그대로</span>
                <span aria-hidden>·</span>
                <span>{row.위치}</span>
                <span aria-hidden>·</span>
                <span>{row.항목} 칸</span>
              </p>
              <p className={`mt-1 ${oldText} leading-relaxed text-foreground-400`}>
                <MaskedText text={row['이후 값']} />
              </p>
              <p className="mt-1 text-caption text-foreground-500">
                행 이름이 바뀌어 같은 행의 칸을 함께 보여 줍니다.
              </p>
            </li>
          )
        }
        return (
          <li key={`${row.위치}-${row.항목}-${i}`} className={diffRowClass(row)}>
            <p className="flex flex-wrap items-center gap-x-1.5 text-caption text-foreground-500">
              <span className="font-medium text-foreground-300">{row.유형}</span>
              <span aria-hidden>·</span>
              <span>{row.위치}</span>
              {row.항목 && (
                <>
                  <span aria-hidden>·</span>
                  <span>{row.항목} 칸</span>
                </>
              )}
            </p>
            {kind !== '추가' && row['이전 값'] && (
              <p className={`mt-1 ${oldText} leading-relaxed text-red-200/80 line-through`}>
                <MaskedText text={row['이전 값']} />
              </p>
            )}
            {kind !== '삭제' && row['이후 값'] && (
              <p className={`mt-1 ${newText} leading-relaxed text-foreground-50`}>
                <MaskedText text={row['이후 값']} />
              </p>
            )}
          </li>
        )
      })}
    </ul>
  )
}

interface ReviewStepProps {
  analysis: VersionAnalysis
  isNewDocument: boolean
  impact: ImpactSuggestion | undefined
  impactError: boolean
  approvalMode: ApprovalMode
  approverName: string
  submitting: boolean
  submitError: string
  onBack: () => void
  onRetryImpact: () => void
  onRequestApproval: (body: ApprovalRequestBody) => void
}

function ReviewStep({
  analysis,
  isNewDocument,
  impact,
  impactError,
  approvalMode,
  approverName,
  submitting,
  submitError,
  onBack,
  onRetryImpact,
  onRequestApproval,
}: ReviewStepProps) {
  // 사용자가 체크를 바꾸기 전까지는 AI 판정 결과를 그대로 쓴다
  const [editedTeams, setEditedTeams] = useState<ImpactCandidate[] | null>(null)
  const [addOpen, setAddOpen] = useState(false)
  const [excludeReason, setExcludeReason] = useState('')
  const [scenario, setScenario] = useState<SummaryScenario>('verified')
  const [summaryOverride, setSummaryOverride] = useState('')

  // 워커가 영향 팀 판정·요약을 아직 채우지 않았을 때 (조회는 자동으로 반복). 요약(몇 초)이 판정(~30초)보다 먼저 온다
  const notReady = impact?.placeholder === true
  const summaryPending = impact != null && !impact.summaryReady
  const teamsPending = impact != null && !impact.teamsReady
  const teams = editedTeams ?? impact?.impactTeams ?? []
  const rows = analysis.changes
  const countOf = (kind: string) =>
    rows.filter((r) => changeKind(r) === kind && !isSameValue(r)).length

  const included = teams.filter((t) => t.checked)
  const excluded = teams.filter((t) => !t.checked)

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

  const setChecked = (name: string, checked: boolean) =>
    setEditedTeams(teams.map((t) => (t.name === name ? { ...t, checked } : t)))

  return (
    <div className="space-y-4">
      {!notReady && (
        <section className="panel flex flex-wrap items-center gap-3 p-3">
          <span className="flex items-center gap-1.5 text-caption uppercase tracking-[0.16em] text-foreground-600">
            <i className="ri-flask-line text-body" /> 결과 시나리오 (데모)
          </span>
          <div className="flex h-8 items-center rounded-full border border-background-600/70 bg-background-900/60 p-1">
            {SCENARIOS.map((item) => (
              <button
                key={item.key}
                type="button"
                onClick={() => setScenario(item.key)}
                className={`h-6 cursor-pointer whitespace-nowrap rounded-full px-3 text-small transition ${scenario === item.key ? 'bg-foreground-50 text-background-950' : 'text-foreground-400 hover:text-foreground-100'}`}
              >
                {item.label}
              </button>
            ))}
          </div>
          <span className="ml-auto text-caption text-foreground-600">
            {scenario === 'verified'
              ? 'AI 3줄 요약이 표시됩니다.'
              : '검증 실패 시 원문이 그대로 표시됩니다.'}
          </span>
        </section>
      )}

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

          <AnalysisNotices
            pii={analysis.pii}
            warnings={analysis.warnings}
            audience="submitter"
          />

          <div className="panel p-4 md:p-5">
            <div className="flex flex-wrap items-center justify-between gap-2">
              <h2 className="text-subtitle text-foreground-50">변경 내용 확인</h2>
              {!isNewDocument && (
                <div className="flex items-center gap-1.5">
                  <Badge tone="accent">추가 {countOf('추가')}</Badge>
                  <Badge tone="warning">수정 {countOf('수정')}</Badge>
                  <Badge>삭제 {countOf('삭제')}</Badge>
                </div>
              )}
            </div>
            {isNewDocument ? (
              <p className="mt-3 rounded-md border border-background-700/70 bg-background-800/30 px-3 py-2.5 text-small text-foreground-400">
                새 문서라 HEAD와 비교하지 않습니다. 승인되면 이 파일이 HEAD v1이 됩니다.
              </p>
            ) : rows.length === 0 ? (
              <p className="mt-3 rounded-md border border-background-700/70 bg-background-800/30 px-3 py-2.5 text-small text-foreground-400">
                HEAD와 내용이 같습니다. 바뀐 곳이 없습니다.
              </p>
            ) : (
              <ChangeRows rows={rows} />
            )}
            {analysis.parser && (
              <p className="mt-3 text-caption text-foreground-600">
                문서 읽기: {analysis.parser.name} {analysis.parser.version}
              </p>
            )}
          </div>

          <div className="panel p-4 md:p-5">
            <h2 className="text-subtitle text-foreground-50">영향 팀 확인</h2>
            <p className="mt-1 text-small leading-relaxed text-foreground-500">
              AI가 영향 있다고 판정한 팀은 이미 알림 대상에 포함되어 있습니다. 불필요한 팀만
              제외하세요.
            </p>
            {teamsPending && teams.length === 0 && (
              <p className="mt-3 flex items-center gap-1.5 text-small text-foreground-500">
                <i className="ri-loader-4-line animate-spin text-body" /> 영향 팀을 판정하고 있어요
              </p>
            )}
            {!impact && (
              <p className="mt-3 flex items-center gap-1.5 text-small text-foreground-500">
                {impactError ? (
                  <>
                    영향 팀 판정 결과를 불러오지 못했습니다.
                    <button
                      type="button"
                      onClick={onRetryImpact}
                      className="cursor-pointer text-primary-300 underline-offset-2 transition hover:text-primary-200 hover:underline"
                    >
                      다시 불러오기
                    </button>
                  </>
                ) : (
                  <>
                    <i className="ri-loader-4-line animate-spin text-body" /> 영향 팀을 판정하고
                    있어요
                  </>
                )}
              </p>
            )}
            <ul className="mt-3 space-y-2">
              {teams.map((team) => (
                <li
                  key={team.name}
                  className={`rounded-md border p-3 transition ${team.checked ? 'border-primary-500/30 bg-primary-500/[0.05]' : 'border-background-700/70 bg-background-800/20 opacity-85'}`}
                >
                  <div className="flex items-start gap-2.5">
                    <button
                      type="button"
                      onClick={() => setChecked(team.name, !team.checked)}
                      aria-label={`${team.name} 알림 대상 ${team.checked ? '제외' : '포함'}`}
                      className={`mt-0.5 flex h-4 w-4 shrink-0 cursor-pointer items-center justify-center rounded-sm border transition ${team.checked ? 'border-primary-400 bg-primary-400 text-background-950' : 'border-background-500 text-transparent'}`}
                    >
                      <i className="ri-check-line text-small" />
                    </button>
                    <div className="min-w-0 flex-1">
                      <div className="flex flex-wrap items-center gap-1.5">
                        <span className="text-lead text-foreground-100">{team.name}</span>
                        <span
                          className={`rounded-sm px-1.5 py-0.5 text-caption uppercase tracking-wider ${CONFIDENCE_CLASS[team.confidence]}`}
                        >
                          확신도 {team.confidence}
                        </span>
                        {!team.checked && (
                          <span className="text-caption text-foreground-600">알림 제외</span>
                        )}
                      </div>
                      <p className="mt-1 text-small leading-relaxed text-foreground-500">
                        {team.reason}
                      </p>
                    </div>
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
              <input
                value={excludeReason}
                onChange={(e) => setExcludeReason(e.target.value)}
                placeholder="제외 사유 (선택 · 판정 개선에 사용)"
                className="h-8 min-w-[180px] flex-1 rounded-md border border-background-600/70 bg-background-800/50 px-2.5 text-small text-foreground-100 outline-none focus:border-primary-500/60"
              />
              <span className="ml-auto text-caption text-foreground-500">
                알림 대상 {included.length}팀
              </span>
            </div>
          </div>
        </section>

        <aside className="space-y-3">
          {summaryPending ? (
            <div className="panel p-4">
              <div className="flex items-center justify-between">
                <h2 className="text-subtitle text-foreground-50">3줄 요약</h2>
                <Badge icon="ri-time-line">준비 중</Badge>
              </div>
              <p className="mt-3 rounded-md border border-background-700/70 bg-background-800/30 px-3 py-2.5 text-small leading-relaxed text-foreground-400">
                AI가 요약을 만들고 있어요. 그동안 바뀐 내용은 왼쪽 변경 목록을 확인하세요.
              </p>
              <label className="mt-3 block">
                <span className="mb-1 block text-caption text-foreground-500">요약 직접 작성</span>
                <textarea
                  value={summaryOverride}
                  onChange={(e) => setSummaryOverride(e.target.value)}
                  maxLength={SUMMARY_MAX}
                  rows={3}
                  placeholder="요약을 직접 작성할 수 있어요 (선택)"
                  className="w-full resize-none rounded-md border border-background-600/70 bg-background-800/50 px-3 py-2 text-small leading-relaxed text-foreground-100 outline-none transition placeholder:text-foreground-600 focus:border-primary-500/60"
                />
              </label>
              <p className="mt-1 text-right text-caption text-foreground-600">
                {summaryOverride.length} / {SUMMARY_MAX}
              </p>
            </div>
          ) : scenario === 'verified' ? (
            <div className="panel p-4">
              <div className="flex items-center justify-between">
                <h2 className="text-subtitle text-foreground-50">AI 3줄 요약</h2>
                <Badge tone="accent" icon="ri-checkbox-circle-line">
                  검증 통과
                </Badge>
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
              <p className="mt-3 border-t border-background-700/60 pt-2.5 text-caption text-foreground-600">
                요약 에이전트 → 검증 에이전트 1회 재작성 후 통과. 승인 시 이 문구가 그대로 알림에
                사용됩니다.
              </p>
            </div>
          ) : (
            <div className="panel border-amber-400/25 p-4">
              <div className="flex items-center justify-between">
                <h2 className="text-subtitle text-foreground-50">3줄 요약</h2>
                <Badge tone="warning" icon="ri-error-warning-line">
                  검증 실패
                </Badge>
              </div>
              <p className="mt-3 rounded-md border border-amber-400/25 bg-amber-400/[0.07] px-3 py-2.5 text-small leading-relaxed text-amber-100">
                AI 요약 생략: 원문 대조 검증을 통과하지 못해 바뀐 문단을 그대로 보여드립니다
              </p>
              <ChangeRows rows={rows} compact />
              <label className="mt-3 block">
                <span className="mb-1 block text-caption text-foreground-500">요약 직접 작성</span>
                <textarea
                  value={summaryOverride}
                  onChange={(e) => setSummaryOverride(e.target.value)}
                  maxLength={SUMMARY_MAX}
                  rows={3}
                  placeholder="요약을 직접 작성할 수 있어요 (선택)"
                  className="w-full resize-none rounded-md border border-background-600/70 bg-background-800/50 px-3 py-2 text-small leading-relaxed text-foreground-100 outline-none transition placeholder:text-foreground-600 focus:border-primary-500/60"
                />
              </label>
              <p className="mt-1 text-right text-caption text-foreground-600">
                {summaryOverride.length} / {SUMMARY_MAX}
              </p>
            </div>
          )}

          <div className="panel p-4">
            {summaryPending && approvalMode !== 'minor' ? (
              <p className="mb-2 flex items-start gap-1.5 rounded-md border border-background-700/70 bg-background-800/40 px-2.5 py-2 text-caption leading-relaxed text-foreground-500">
                <i className="ri-information-line mt-px text-body text-primary-400" />
                요약을 만드는 중입니다. 기다리거나 직접 작성하면 보낼 수 있어요.
              </p>
            ) : (
              scenario === 'failed' && (
                <p className="mb-2 flex items-start gap-1.5 rounded-md border border-background-700/70 bg-background-800/40 px-2.5 py-2 text-caption leading-relaxed text-foreground-500">
                  <i className="ri-information-line mt-px text-body text-primary-400" />
                  요약을 직접 작성하지 않으면 바뀐 문단 원문이 그대로 알림에 전달됩니다.
                </p>
              )
            )}
            <button
              type="button"
              disabled={submitting || !impact || waitReason !== ''}
              onClick={() =>
                onRequestApproval({
                  teams: included.map((t) => t.name),
                  excludeReason,
                  summaryOverride,
                })
              }
              className="h-9 w-full cursor-pointer whitespace-nowrap rounded-md bg-primary-500 text-body font-semibold text-background-950 shadow-glow transition hover:bg-primary-400 disabled:cursor-default disabled:opacity-60"
            >
              {waitReason
                ? waitReason
                : approvalMode === 'minor'
                ? '경미한 변경으로 바로 반영'
                : approvalMode === 'self'
                ? '본인 승인으로 반영'
                : approvalMode === 'skip'
                  ? 'HEAD에 바로 반영'
                  : '승인 요청 보내기'}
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
                  ? '승인 생략 문서라 승인 없이 반영됩니다. 영향 팀 알림은 똑같이 갑니다.'
                  : `승인자: ${approverName}. 제출 뒤에도 승인권자를 바꾸거나 제출을 취소할 수 있습니다.`}
            </p>
            <button
              type="button"
              onClick={onBack}
              className="mt-2 w-full cursor-pointer text-caption text-foreground-500 transition hover:text-foreground-100"
            >
              이전 단계로
            </button>
          </div>
        </aside>
      </div>
    </div>
  )
}

export default ReviewStep
