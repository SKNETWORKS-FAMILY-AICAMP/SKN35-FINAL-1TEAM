import { Fragment } from 'react'

import type { PiiSummary, PiiType } from '../api/documents'

// 분석 결과의 문서 점검 안내: 가린 개인정보, 파싱 경고.
// AI 지시로 보이는 문장은 여기서 보여 주지 않는다 — 분석 실패로 업로드 화면에 돌아간다 (SUB-03).
// 제출 확인(ReviewStep)과 승인 화면(DocumentReviewPage)이 같이 쓴다.

const PII_LABEL: Record<PiiType, string> = {
  RRN: '주민등록번호',
  PHONE: '전화번호',
  ACCOUNT: '계좌번호',
  ADDRESS: '주소',
}

// backend/app/safety/pii/patterns.py MASK_TOKEN 과 같은 모양
const MASK_TOKEN = /\[(RRN|PHONE|ACCOUNT|ADDRESS)_([0-9a-f]{8})\]/g

function piiBreakdown(pii: PiiSummary) {
  return (Object.entries(pii.by_type) as [PiiType, number][])
    .filter(([, n]) => n > 0)
    .map(([type, n]) => `${PII_LABEL[type] ?? type} ${n}`)
    .join(', ')
}

// 글 속 마스킹 토큰을 "전화번호 가림" 칩으로 바꿔 보여 준다
export function MaskedText({ text }: { text: string }) {
  const parts = text.split(MASK_TOKEN)
  if (parts.length === 1) return <>{text}</>
  // split 에 캡처 그룹이 둘이라 [글, 종류, 해시, 글, 종류, 해시, …] 순서로 나온다.
  // 해시 앞 4자리를 같이 보여 줘야 "다른 번호로 바뀜"이 구분된다.
  return (
    <>
      {parts.map((part, i) =>
        i % 3 === 2 ? null : i % 3 === 0 ? (
          <Fragment key={i}>{part}</Fragment>
        ) : (
          <span
            key={i}
            title="개인정보라 가렸습니다. 같은 값은 같은 표시가 됩니다."
            className="mx-0.5 inline-flex items-center gap-1 rounded-sm border border-background-600/80 bg-background-700/60 px-1.5 align-baseline text-caption text-foreground-300 no-underline"
          >
            <i className="ri-eye-off-line text-caption" />
            {PII_LABEL[part as PiiType]} 가림
            <span className="text-foreground-500">{parts[i + 1].slice(0, 4)}</span>
          </span>
        ),
      )}
    </>
  )
}

interface AnalysisNoticesProps {
  pii?: PiiSummary
  warnings?: string[]
  // 승인 화면은 승인자 입장의 문구를 쓴다
  audience: 'submitter' | 'approver'
}

function AnalysisNotices({ pii, warnings = [], audience }: AnalysisNoticesProps) {
  const piiCount = pii?.total ?? 0
  if (piiCount === 0 && warnings.length === 0) return null

  return (
    <div className="space-y-3">
      {piiCount > 0 && pii && (
        <div className="panel flex items-start gap-2.5 p-4">
          <i className="ri-eye-off-line mt-0.5 text-subtitle text-primary-300" />
          <div className="min-w-0">
            <p className="text-lead font-medium text-foreground-100">
              {audience === 'submitter'
                ? `개인정보 ${piiCount}건을 가렸습니다`
                : `개인정보 ${piiCount}건 감지`}
              <span className="ml-1.5 text-small font-normal text-foreground-500">
                {piiBreakdown(pii)}
              </span>
            </p>
            <p className="mt-0.5 text-small leading-relaxed text-foreground-400">
              {audience === 'submitter'
                ? '변경 목록·AI 판정·알림에는 가린 표시로만 나갑니다. 원본 파일은 그대로 보관됩니다.'
                : '반영해도 DB·검색·AI에는 가린 내용만 들어갑니다. 원본 파일에는 그대로 남아 있습니다.'}
            </p>
          </div>
        </div>
      )}

      {warnings.length > 0 && (
        <div className="panel flex items-start gap-2.5 p-4">
          <i className="ri-information-line mt-0.5 text-subtitle text-foreground-400" />
          <div className="min-w-0">
            <p className="text-lead font-medium text-foreground-100">문서를 읽으며 확인한 점</p>
            <ul className="mt-1 space-y-0.5">
              {warnings.map((w) => (
                <li key={w} className="text-small leading-relaxed text-foreground-400">
                  {w}
                </li>
              ))}
            </ul>
          </div>
        </div>
      )}
    </div>
  )
}

export default AnalysisNotices
