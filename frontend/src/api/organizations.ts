import { queryOptions } from '@tanstack/react-query'

import { request } from './client'

export type UserLevel = 'LIMITED' | 'MANAGER' | 'ADMIN'

// 프로젝트를 만들 수 있는 등급 (backend/app/projects/service.py 의 PROJECT_CREATOR_LEVELS)
export const PROJECT_CREATOR_LEVELS: UserLevel[] = ['MANAGER', 'ADMIN']

// backend/app/organizations/schemas.py
export interface CompanyUser {
  user_id: number
  dept_id: number | null
  name: string
  email: string
  user_type: UserLevel
}

export interface Department {
  dept_id: number
  name: string
  description: string | null
}

export interface DepartmentCreateRequest {
  name: string
  description: string
}

export function getCompanyUsers() {
  return request<{ users: CompanyUser[] }>('/companies/users')
}

export const organizationQueries = {
  users: () =>
    queryOptions({
      queryKey: ['companies', 'users'],
      queryFn: getCompanyUsers,
      select: (data) => data.users,
    }),
  departments: () =>
    queryOptions({
      queryKey: ['companies', 'departments'],
      queryFn: () => request<{ departments: Department[] }>('/companies/departments'),
      select: (data) => data.departments,
    }),
}

// 부서 생성: ADMIN 만 가능
export function createDepartment(body: DepartmentCreateRequest) {
  return request<Department>('/companies/departments', {
    method: 'POST',
    body: JSON.stringify(body),
  })
}

// backend/app/organizations/schemas.py 의 CompanyResponse
export interface Company {
  company_id: number
  name: string | null
  email_domain: string
}

export const companyQueries = {
  mine: () =>
    queryOptions({
      queryKey: ['companies', 'mine'],
      queryFn: () => request<Company>('/companies'),
    }),
}

// 아래는 모두 ADMIN 만 가능

// 회사 이름 수정 (메일 도메인은 바꿀 수 없음)
export function updateCompany(name: string) {
  return request<Company>('/companies', { method: 'PATCH', body: JSON.stringify({ name }) })
}

// 부서 수정: 보낸 항목만 바뀐다
export function updateDepartment(deptId: number, body: Partial<DepartmentCreateRequest>) {
  return request<Department>(`/companies/departments/${deptId}`, {
    method: 'PATCH',
    body: JSON.stringify(body),
  })
}

// 부서 삭제: 소속 직원은 부서 없음으로 바뀐다
export function deleteDepartment(deptId: number) {
  return request<void>(`/companies/departments/${deptId}`, { method: 'DELETE' })
}

// 직원 권한 변경: LIMITED·MANAGER 사이만
export function updateUserType(userId: number, userType: Exclude<UserLevel, 'ADMIN'>) {
  return request<CompanyUser>(`/companies/users/${userId}/user-type`, {
    method: 'PATCH',
    body: JSON.stringify({ user_type: userType }),
  })
}

// 직원 부서 이동
export function updateUserDepartment(userId: number, deptId: number) {
  return request<CompanyUser>(`/companies/users/${userId}/department`, {
    method: 'PATCH',
    body: JSON.stringify({ dept_id: deptId }),
  })
}

// 직원 삭제(비활성화): 로그인할 수 없게 되고 되돌릴 수 없다
export function deleteUser(userId: number) {
  return request<void>(`/companies/users/${userId}`, { method: 'DELETE' })
}
