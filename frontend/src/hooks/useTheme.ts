import { useEffect, useSyncExternalStore } from 'react'

// 앱 화면(로그인 후)의 밝은·어두운 테마. 랜딩·로그인 화면은 늘 어두운 테마다
export type Theme = 'dark' | 'light'

const STORAGE_KEY = 'theme'
const listeners = new Set<() => void>()

function readTheme(): Theme {
  return localStorage.getItem(STORAGE_KEY) === 'light' ? 'light' : 'dark'
}

let current: Theme = readTheme()

function subscribe(listener: () => void) {
  listeners.add(listener)
  return () => listeners.delete(listener)
}

export function setTheme(theme: Theme) {
  current = theme
  localStorage.setItem(STORAGE_KEY, theme)
  listeners.forEach((listener) => listener())
}

export function useTheme() {
  const theme = useSyncExternalStore(subscribe, () => current)
  return { theme, toggle: () => setTheme(theme === 'dark' ? 'light' : 'dark') }
}

// AppLayout 에서만 쓴다: 앱 화면에 있는 동안 <html data-theme> 를 붙이고, 나가면 뗀다
export function useApplyTheme() {
  const { theme } = useTheme()
  useEffect(() => {
    const root = document.documentElement
    root.dataset.theme = theme
    return () => {
      delete root.dataset.theme
    }
  }, [theme])
}
