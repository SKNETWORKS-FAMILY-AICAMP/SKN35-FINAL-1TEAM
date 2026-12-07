import { useEffect, useState } from 'react'

// 입력이 delay 동안 멈추면 그 값을 돌려준다 (검색어를 서버로 보낼 때 글자마다 부르지 않게)
export function useDebouncedValue<T>(value: T, delay = 250) {
  const [debounced, setDebounced] = useState(value)

  useEffect(() => {
    const timer = window.setTimeout(() => setDebounced(value), delay)
    return () => window.clearTimeout(timer)
  }, [value, delay])

  return debounced
}
