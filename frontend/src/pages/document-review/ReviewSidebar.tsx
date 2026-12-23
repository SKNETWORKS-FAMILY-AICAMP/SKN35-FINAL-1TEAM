import {
  APPROVAL_POLICY_LABEL,
  changeItemsOf,
  type ChangeItem,
  type DocumentReview,
} from '../../api/documents'
import Badge from '../../components/Badge'
import type { ApprovalStatus } from './ApprovalPanel'

const CHANGE_TYPES: ChangeItem['type'][] = ['추가', '삭제', '수정']

const CHANGE_STYLE: Record<ChangeItem['type'], { bar: string; text: string }> = {
  추가: { bar: 'bg-accent-500', text: 'text-accent-400' },
  삭제: { bar: 'bg-red-400', text: 'text-red-300' },
  수정: { bar: 'bg-amber-400', text: 'text-amber-300' },
}

const APPROVAL_STATUS = {
  pending: {
    icon: 'ri-time-line',
    color: 'text-foreground-300',
    label: '승인 대기 중',
    desc: '이 문서는 승인권자만 처리할 수 있습니다.',
  },
  approved: {
    icon: 'ri-checkbox-circle-fill',
    color: 'text-accent-300',
    label: '승인 완료 · HEAD 반영',
    desc: '3줄 요약이 확정된 팀에 발송되었습니다.',
  },
  rejected: {
    icon: 'ri-close-circle-fill',
    color: 'text-red-300',
    label: '반려됨',
    desc: '반려 사유는 작성자와 같은 팀에만 공개됩니다.',
  },
  canceled: {
    icon: 'ri-arrow-go-back-line',
    color: 'text-foreground-400',
    label: '제출 취소됨',
    desc: '제출자가 승인 요청을 취소해 HEAD에 반영되지 않습니다.',
  },
} satisfies Record<ApprovalStatus, { icon: string; color: string; label: string; desc: string }>

// 승인된 문서의 알림 안내. 요약이나 대상 팀이 없는데 "3줄 요약 발송"이라고 하지 않는다
function approvedDesc(review: DocumentReview) {
  if (review.autoMinor) return '경미한 변경으로 바로 반영되었습니다.'
  if (review.scope === '팀 내부') return '소유 팀에 승인 완료 알림이 발송되었습니다.'
  if (review.teams.length === 0) return '알림 대상 영향 팀이 없어 변경 알림은 보내지 않았습니다.'
  if (review.summary.length === 0) return '확정된 팀에 요약 없이 승인 알림만 발송되었습니다.'
  return APPROVAL_STATUS.approved.desc
}

function scrollToParagraph(paragraphId: string) {
  document
    .getElementById(`anchor-${paragraphId}`)
    ?.scrollIntoView({ behavior: 'smooth', block: 'center' })
}

interface ReviewSidebarProps {
  review: DocumentReview
  approvalStatus: ApprovalStatus
  onResetApproval?: () => void
}

function ReviewSidebar({ review, approvalStatus, onResetApproval }: ReviewSidebarProps) {
  const changeItems = changeItemsOf(review.view)
  const counts = Object.fromEntries(
    CHANGE_TYPES.map((type) => [type, changeItems.filter((c) => c.type === type).length]),
  ) as Record<ChangeItem['type'], number>
  // 보낸 변경 목록과 같은 기준: 수신자 없는 팀은 응답할 사람이 없으니 분모에서 뺀다
  const answerable = review.teams.filter((t) => t.total > 0)
  const doneCount = answerable.filter((t) => t.state === 'done').length
  const status = APPROVAL_STATUS[approvalStatus]

  return (
    <aside className="space-y-3 xl:sticky xl:top-[96px] xl:self-start">
      <div className="panel p-4">
        <div className="flex items-center justify-between">
          <h2 className="text-subtitle font-semibold text-foreground-50">변경 요약</h2>
          <span className="text-caption uppercase tracking-[0.14em] text-foreground-600">
            총 {changeItems.length}건
          </span>
        </div>
        <div className="mt-3 grid grid-cols-3 divide-x divide-background-700/60">
          {CHANGE_TYPES.map((type) => (
            <div key={type} className="px-2 py-1 text-center">
              <p className={`stat-value text-heading leading-none ${CHANGE_STYLE[type].text}`}>
                {counts[type]}
              </p>
              <p className="mt-1 text-caption text-foreground-500">{type}</p>
            </div>
          ))}
        </div>
        <ul className="mt-3 space-y-1">
          {changeItems.map((item) => (
            <li key={item.paragraphId}>
              <button
                type="button"
                onClick={() => scrollToParagraph(item.paragraphId)}
                className="flex w-full cursor-pointer items-start gap-2 rounded-sm px-1.5 py-1.5 text-left transition hover:bg-background-800/60"
              >
                <span
                  className={`mt-1.5 h-1.5 w-1.5 shrink-0 rounded-full ${CHANGE_STYLE[item.type].bar}`}
                />
                <span className="min-w-0 flex-1 text-small leading-relaxed text-foreground-300">
                  {item.label}
                </span>
                <i className="ri-arrow-down-s-line mt-0.5 text-body text-foreground-600" />
              </button>
            </li>
          ))}
        </ul>
      </div>

      <div className="panel p-4">
        <div className="flex items-center justify-between">
          <h2 className="text-subtitle font-semibold text-foreground-50">3줄 요약</h2>
          {review.verification.passed && (
            <Badge tone="accent" icon="ri-checkbox-circle-line">
              검증 통과
            </Badge>
          )}
        </div>
        {review.summary.length === 0 && (
          <p className="mt-3 text-small text-foreground-500">저장된 요약이 없습니다.</p>
        )}
        <ol className="mt-3 space-y-2">
          {review.summary.map((line, i) => (
            <li key={line} className="flex gap-2 text-small leading-relaxed text-foreground-300">
              <span className="flex h-5 w-5 shrink-0 items-center justify-center rounded-full bg-background-700/80 text-caption text-foreground-400">
                {i + 1}
              </span>
              {line}
            </li>
          ))}
        </ol>
        {/* 요약 검증 기록은 버전 API에 없어 실서버에서는 비어 있다. 검증한 에이전트가 있을 때만 보인다 */}
        {review.verification.agent && (
          <p className="mt-3 flex items-center gap-1 border-t border-background-700/60 pt-2.5 text-caption text-foreground-600">
            <i className="ri-robot-2-line text-body text-primary-400" />
            {review.verification.agent} · 재작성 {review.verification.rewrites}회 ·{' '}
            {review.verification.checkedAt}
          </p>
        )}
      </div>

      {review.scope !== '팀 내부' && !review.autoMinor && <div className="panel p-4">
        <div className="flex items-center justify-between">
          <h2 className="text-subtitle font-semibold text-foreground-50">팀별 읽음</h2>
          <span className="text-caption text-foreground-500">
            {doneCount}/{answerable.length}팀 응답
          </span>
        </div>
        <ul className="mt-2 divide-y divide-background-700/60">
          {review.teams.map((team) => (
            <li key={team.name} className="flex items-center justify-between gap-2 py-2.5">
              <span className="flex items-center gap-1.5 text-body text-foreground-100">
                <span
                  className={`h-1.5 w-1.5 rounded-full ${team.total === 0 ? 'bg-foreground-600' : team.state === 'done' ? 'bg-accent-400' : 'bg-amber-400'}`}
                />
                {team.name}
              </span>
              <span
                className={`text-caption ${team.read === team.total && team.total > 0 ? 'text-accent-400' : 'text-foreground-400'}`}
              >
                {team.total === 0 ? '수신자 없음' : `읽음 ${team.read}/${team.total}`}
              </span>
            </li>
          ))}
        </ul>
        <p className="mt-2.5 text-caption leading-relaxed text-foreground-600">
          팀원이 작업 필요·작업 불필요 중 하나를 누르면 읽음 수가 올라갑니다. 2일 동안 응답이 없으면
          리마인드가 갑니다.
        </p>
      </div>}

      <div className="panel p-4">
        <h2 className="text-subtitle font-semibold text-foreground-50">승인 상태</h2>
        <p className={`mt-2 flex items-center gap-1.5 text-body ${status.color}`}>
          <i className={status.icon} />
          {status.label}
        </p>
        <p className="mt-1.5 text-caption leading-relaxed text-foreground-500">
          {approvalStatus === 'approved' ? approvedDesc(review) : status.desc}
        </p>
        <dl className="mt-3 space-y-1 border-t border-background-700/60 pt-2.5 text-caption">
          <div className="flex justify-between gap-2">
            <dt className="text-foreground-500">승인권자</dt>
            <dd className="text-foreground-200">
              {review.approver}
              {review.autoMinor
                ? ' (자동 반영(경미))'
                : (review.isSelfApproval ?? (review.approverUserId != null && review.submitterUserId != null
                    ? review.approverUserId === review.submitterUserId
                    : review.approver === review.submitter)) && ' (자기 승인)'}
            </dd>
          </div>
          <div className="flex justify-between gap-2">
            <dt className="text-foreground-500">문서 승인 설정</dt>
            <dd className="text-foreground-200">{APPROVAL_POLICY_LABEL[review.approvalPolicy]}</dd>
          </div>
        </dl>
        {onResetApproval && approvalStatus !== 'pending' && (
          <button
            type="button"
            onClick={onResetApproval}
            className="mt-2 cursor-pointer text-caption text-foreground-400 underline-offset-2 hover:text-foreground-100 hover:underline"
          >
            되돌리기
          </button>
        )}
      </div>
    </aside>
  )
}

export default ReviewSidebar
