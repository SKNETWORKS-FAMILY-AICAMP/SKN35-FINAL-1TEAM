import { useQuery } from '@tanstack/react-query'
import { useState, type FormEvent, type KeyboardEvent } from 'react'

import { organizationQueries } from '../../api/organizations'
import type { TeamCreateFromInvitation } from '../../api/project'
import SelectBox from '../../components/SelectBox'
import UserMetaBadges from '../../components/UserMetaBadges'

const MAX_TEAM_NAME = 50
const MAX_DESCRIPTION = 300
const MAX_KEYWORDS = 20

// 기획서 4-1 팀 생성 폼 상단의 키워드 예시
const KEYWORD_EXAMPLES = [
  {
    team: '주문·결제 개발',
    description: '주문·결제·배송비 계산 API를 담당',
    keywords: '결제, 주문, 배송비, 쿠폰, calcShippingFee, order 테이블',
  },
  {
    team: '디자인&퍼블리싱',
    description: '화면 디자인과 UI 가이드를 담당',
    keywords: '화면, 배지, 버튼, 안내 문구, SCR-로 시작하는 화면 ID',
  },
  {
    team: 'QA',
    description: '테스트 케이스와 검수를 담당',
    keywords: '테스트 케이스, 경계값, 검수 기준, TC-로 시작하는 ID',
  },
]

const inputClass =
  'h-10 w-full rounded-md border border-background-600/70 bg-background-800/50 px-3 text-body text-foreground-100 outline-none transition placeholder:text-foreground-600 focus:border-primary-500/60'

interface TeamCreateFormProps {
  myUserId: number
  // PM·다른 PL·초대 대기 중인 사람은 팀원으로 초대할 수 없다
  excludedUserIds: number[]
  submitting: boolean
  error: string
  onSubmit: (body: TeamCreateFromInvitation) => void
}

function TeamCreateForm({
  myUserId,
  excludedUserIds,
  submitting,
  error,
  onSubmit,
}: TeamCreateFormProps) {
  const { data: users = [] } = useQuery(organizationQueries.users())
  const { data: departments = [] } = useQuery(organizationQueries.departments())
  const [deptFilter, setDeptFilter] = useState('')
  const [name, setName] = useState('')
  const [description, setDescription] = useState('')
  const [keywordInput, setKeywordInput] = useState('')
  const [keywords, setKeywords] = useState<string[]>([])
  const [memberIds, setMemberIds] = useState<number[]>([])
  const [formError, setFormError] = useState('')

  const candidates = users.filter(
    (u) =>
      u.user_id !== myUserId &&
      !excludedUserIds.includes(u.user_id) &&
      (!deptFilter ||
        (deptFilter === 'none' ? u.dept_id === null : u.dept_id === Number(deptFilter))),
  )

  const addKeywords = (raw: string) => {
    const next = raw
      .split(',')
      .map((k) => k.trim())
      .filter((k) => k && !keywords.includes(k))
    if (next.length) setKeywords((prev) => [...prev, ...next].slice(0, MAX_KEYWORDS))
    setKeywordInput('')
  }

  const handleKeywordKey = (e: KeyboardEvent<HTMLInputElement>) => {
    // 한글 조합 중 Enter 는 무시한다. 조합 중에 추가하면 마지막 글자가 입력칸에 남는다
    if (e.nativeEvent.isComposing) return
    if (e.key === 'Enter' || e.key === ',') {
      e.preventDefault()
      addKeywords(keywordInput)
    } else if (e.key === 'Backspace' && !keywordInput && keywords.length) {
      setKeywords((prev) => prev.slice(0, -1))
    }
  }

  const toggleMember = (userId: number) =>
    setMemberIds((prev) =>
      prev.includes(userId) ? prev.filter((id) => id !== userId) : [...prev, userId],
    )

  const handleSubmit = (e: FormEvent) => {
    e.preventDefault()
    const allKeywords = keywordInput.trim() ? [...keywords, keywordInput.trim()] : keywords
    if (!name.trim()) {
      setFormError('팀 이름을 입력해 주세요.')
      return
    }
    if (allKeywords.length === 0) {
      setFormError('키워드를 하나 이상 입력해 주세요. 영향 팀 판정의 주 근거가 됩니다.')
      return
    }
    setFormError('')
    onSubmit({
      name: name.trim(),
      description: description.trim(),
      keywords: allKeywords,
      member_user_ids: memberIds,
    })
  }

  return (
    <form onSubmit={handleSubmit} className="space-y-5" noValidate>
      <div className="rounded-md border border-background-700/70 bg-background-900/40 p-4">
        <p className="text-subtitle text-foreground-100">키워드 예시</p>
        <p className="mt-1 text-small text-foreground-500">
          팀이 담당하는 업무 용어, API명, 테이블명, 화면 ID처럼 문서에 실제로 나오는 단어를 쓰세요.
          "개발", "기획"처럼 너무 넓은 단어는 모든 변경에 걸려서 피합니다.
        </p>
        <ul className="mt-3 space-y-2">
          {KEYWORD_EXAMPLES.map((ex) => (
            <li key={ex.team} className="text-small leading-relaxed">
              <span className="text-foreground-100">{ex.team}</span>
              <span className="text-foreground-500"> · {ex.description}</span>
              <p className="text-foreground-400">{ex.keywords}</p>
            </li>
          ))}
        </ul>
      </div>

      <label className="block">
        <span className="mb-1.5 block text-small text-foreground-500">팀 이름</span>
        <input
          value={name}
          onChange={(e) => setName(e.target.value)}
          maxLength={MAX_TEAM_NAME}
          placeholder="예: 주문·결제 개발"
          autoFocus
          className={inputClass}
        />
      </label>

      <label className="block">
        <span className="mb-1.5 block text-small text-foreground-500">팀 설명</span>
        <textarea
          value={description}
          onChange={(e) => setDescription(e.target.value)}
          maxLength={MAX_DESCRIPTION}
          rows={2}
          placeholder="예: 주문·결제·배송비 계산 API를 담당"
          className="w-full resize-none rounded-md border border-background-600/70 bg-background-800/50 px-3 py-2 text-body leading-relaxed text-foreground-100 outline-none transition placeholder:text-foreground-600 focus:border-primary-500/60"
        />
      </label>

      <div>
        <span className="mb-1.5 block text-small text-foreground-500">
          키워드 <span className="text-foreground-600">(Enter 또는 쉼표로 추가, 작업 중에도 수정 가능)</span>
        </span>
        <div className="flex min-h-10 flex-wrap items-center gap-1.5 rounded-md border border-background-600/70 bg-background-800/50 px-2 py-1.5 focus-within:border-primary-500/60">
          {keywords.map((k) => (
            <span
              key={k}
              className="flex items-center gap-1 rounded-full border border-primary-500/30 bg-primary-500/10 px-2 py-0.5 text-small text-primary-200"
            >
              {k}
              <button
                type="button"
                onClick={() => setKeywords((prev) => prev.filter((x) => x !== k))}
                aria-label={`${k} 삭제`}
                className="cursor-pointer text-primary-300 hover:text-foreground-50"
              >
                <i className="ri-close-line" />
              </button>
            </span>
          ))}
          <input
            value={keywordInput}
            onChange={(e) => setKeywordInput(e.target.value)}
            onKeyDown={handleKeywordKey}
            onBlur={() => keywordInput.trim() && addKeywords(keywordInput)}
            placeholder={keywords.length ? '' : '결제, 주문, calcShippingFee'}
            className="h-7 min-w-[140px] flex-1 bg-transparent px-1 text-body text-foreground-100 outline-none placeholder:text-foreground-600"
          />
        </div>
      </div>

      <div>
        <div className="mb-1.5 flex flex-wrap items-center justify-between gap-2">
          <span className="text-small text-foreground-500">
            멤버 초대 <span className="text-foreground-600">(팀을 만들면 초대가 갑니다)</span>
          </span>
          {/* 고른 멤버는 필터를 바꿔도 그대로 남는다 */}
          <SelectBox
            compact
            wrapperClassName="block w-40"
            value={deptFilter}
            onChange={(e) => setDeptFilter(e.target.value)}
            aria-label="부서 필터"
          >
            <option value="">전체 부서</option>
            {departments.map((d) => (
              <option key={d.dept_id} value={d.dept_id}>
                {d.name}
              </option>
            ))}
            <option value="none">부서 없음</option>
          </SelectBox>
        </div>
        <ul className="max-h-[220px] divide-y divide-background-700/60 overflow-y-auto rounded-md border border-background-700/70">
          {candidates.length === 0 && (
            <li className="px-3 py-4 text-center text-small text-foreground-500">
              {deptFilter
                ? '이 부서에는 초대할 수 있는 직원이 없습니다.'
                : '초대할 수 있는 직원이 없습니다.'}
            </li>
          )}
          {candidates.map((u) => (
            <li key={u.user_id}>
              <label className="flex cursor-pointer items-center gap-3 px-3 py-2.5 hover:bg-background-800/50">
                <input
                  type="checkbox"
                  checked={memberIds.includes(u.user_id)}
                  onChange={() => toggleMember(u.user_id)}
                  className="h-4 w-4 cursor-pointer accent-primary-500"
                />
                <span className="min-w-0 flex-1">
                  <span className="block truncate text-body text-foreground-100">{u.name}</span>
                  <span className="block truncate text-caption text-foreground-500">{u.email}</span>
                </span>
                <UserMetaBadges user={u} />
              </label>
            </li>
          ))}
        </ul>
      </div>

      {(formError || error) && (
        <p role="alert" className="text-small text-red-300">
          {formError || error}
        </p>
      )}
      <button
        type="submit"
        disabled={submitting}
        className="h-10 w-full cursor-pointer whitespace-nowrap rounded-md bg-primary-500 text-body font-semibold text-background-950 transition hover:bg-primary-400 disabled:cursor-default disabled:opacity-60"
      >
        {submitting ? '만드는 중…' : `팀 만들기${memberIds.length ? ` · 멤버 ${memberIds.length}명 초대` : ''}`}
      </button>
    </form>
  )
}

export default TeamCreateForm
