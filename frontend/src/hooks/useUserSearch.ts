import { useQuery } from '@tanstack/react-query'

import { organizationQueries, type UserLevel } from '../api/organizations'
import { useDebouncedValue } from './useDebouncedValue'

// 직원을 고르는 화면은 검색 결과를 이만큼만 받는다. 더 있으면 검색어를 더 입력하게 한다
export const USER_SEARCH_LIMIT = 50

interface UserSearchOptions {
  keyword: string
  // '' 전체 / 'none' 부서 없음 / 부서 id
  deptFilter: string
  userTypes?: UserLevel[]
  enabled?: boolean
}

// 직원 고르기용 서버 검색: 입력이 멈추면 이름·이메일·부서·권한 조건으로 한 번만 부른다
export function useUserSearch({ keyword, deptFilter, userTypes, enabled = true }: UserSearchOptions) {
  const q = useDebouncedValue(keyword.trim())

  const { data, isPending } = useQuery({
    ...organizationQueries.users({
      size: USER_SEARCH_LIMIT,
      q: q || undefined,
      dept_id: deptFilter === 'none' ? 'none' : deptFilter ? Number(deptFilter) : undefined,
      user_type: userTypes,
    }),
    enabled,
  })

  const users = data?.users ?? []
  return {
    users,
    total: data?.total ?? 0,
    isPending,
    // 결과가 잘렸으면 검색어를 더 입력하라고 안내한다
    truncated: (data?.total ?? 0) > users.length,
  }
}
