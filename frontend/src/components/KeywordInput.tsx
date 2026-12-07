import type { KeyboardEvent } from 'react'

import { MAX_TEAM_KEYWORDS } from './keywords'

interface KeywordInputProps {
  keywords: string[]
  input: string
  onKeywordsChange: (keywords: string[]) => void
  onInputChange: (input: string) => void
  placeholder?: string
}

// 팀 키워드 칩 입력: Enter 또는 쉼표로 추가, 빈 칸에서 Backspace 면 마지막 칩 삭제
function KeywordInput({
  keywords,
  input,
  onKeywordsChange,
  onInputChange,
  placeholder = '결제, 주문, calcShippingFee',
}: KeywordInputProps) {
  const addKeywords = (raw: string) => {
    const next = raw
      .split(',')
      .map((k) => k.trim())
      .filter((k, i, all) => k && !keywords.includes(k) && all.indexOf(k) === i)
    if (next.length) onKeywordsChange([...keywords, ...next].slice(0, MAX_TEAM_KEYWORDS))
    onInputChange('')
  }

  const handleKey = (e: KeyboardEvent<HTMLInputElement>) => {
    // 한글 조합 중 Enter 는 무시한다. 조합 중에 추가하면 마지막 글자가 입력칸에 남는다
    if (e.nativeEvent.isComposing) return
    if (e.key === 'Enter' || e.key === ',') {
      e.preventDefault()
      addKeywords(input)
    } else if (e.key === 'Backspace' && !input && keywords.length) {
      onKeywordsChange(keywords.slice(0, -1))
    }
  }

  return (
    <div className="flex min-h-10 flex-wrap items-center gap-1.5 rounded-md border border-background-600/70 bg-background-800/50 px-2 py-1.5 focus-within:border-primary-500/60">
      {keywords.map((k) => (
        <span
          key={k}
          className="flex items-center gap-1 rounded-full border border-primary-500/30 bg-primary-500/10 px-2 py-0.5 text-small text-primary-200"
        >
          {k}
          <button
            type="button"
            onClick={() => onKeywordsChange(keywords.filter((x) => x !== k))}
            aria-label={`${k} 삭제`}
            className="cursor-pointer text-primary-300 hover:text-foreground-50"
          >
            <i className="ri-close-line" />
          </button>
        </span>
      ))}
      <input
        value={input}
        onChange={(e) => onInputChange(e.target.value)}
        onKeyDown={handleKey}
        onBlur={() => input.trim() && addKeywords(input)}
        placeholder={keywords.length ? '' : placeholder}
        aria-label="키워드 입력"
        className="h-7 min-w-[140px] flex-1 bg-transparent px-1 text-body text-foreground-100 outline-none placeholder:text-foreground-600"
      />
    </div>
  )
}

export default KeywordInput
