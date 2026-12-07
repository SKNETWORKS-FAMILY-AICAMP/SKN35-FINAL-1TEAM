export const MAX_TEAM_KEYWORDS = 20

// 입력칸에 남은 글자까지 합친 키워드 (제출 직전에 쓴다)
export const withPendingKeyword = (keywords: string[], input: string) =>
  input.trim() && !keywords.includes(input.trim()) ? [...keywords, input.trim()] : keywords
