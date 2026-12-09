import { keepPreviousData, queryOptions } from '@tanstack/react-query'

import { request, requestBlob } from './client'

export type UserLevel = 'LIMITED' | 'MANAGER' | 'ADMIN'

export const USER_LEVEL_LABEL: Record<UserLevel, string> = {
  LIMITED: '일반',
  MANAGER: '매니저',
  ADMIN: '관리자',
}

// INVITED: 엑셀로 등록됐고 아직 비밀번호를 정하지 않음
export type UserStatus = 'INVITED' | 'ACTIVE'

// 프로젝트를 만들 수 있는 등급 (backend/app/projects/service.py 의 PROJECT_CREATOR_LEVELS)
export const PROJECT_CREATOR_LEVELS: UserLevel[] = ['MANAGER', 'ADMIN']

// backend/app/organizations/schemas.py
export interface CompanyUser {
  user_id: number
  dept_id: number | null
  name: string
  email: string
  user_type: UserLevel
  status: UserStatus
}

export interface Department {
  dept_id: number
  name: string
  description: string | null
}

// 부서 목록에만 재직 직원 수가 붙는다
export interface DepartmentListItem extends Department {
  member_count: number
}

// 직원 목록 조회 조건 (보낸 조건만 적용). dept_id 'none' 은 부서 없는 직원
export interface CompanyUserFilter {
  page?: number
  size?: number
  dept_id?: number | 'none'
  q?: string
  user_type?: UserLevel[]
}

// 직원 목록 한 페이지 (이름순)
export interface CompanyUserPage {
  users: CompanyUser[]
  total: number
  page: number
  size: number
}

export interface DepartmentCreateRequest {
  name: string
  description: string
}

export function getCompanyUsers(filter: CompanyUserFilter = {}) {
  const params = new URLSearchParams()
  if (filter.page) params.set('page', String(filter.page))
  if (filter.size) params.set('size', String(filter.size))
  if (filter.dept_id !== undefined) params.set('dept_id', String(filter.dept_id))
  if (filter.q?.trim()) params.set('q', filter.q.trim())
  for (const level of filter.user_type ?? []) params.append('user_type', level)
  const query = params.toString()
  return request<CompanyUserPage>(`/companies/users${query ? `?${query}` : ''}`)
}

export const organizationQueries = {
  // 직원 목록은 모두 이 키 아래에 있어 ['companies', 'users'] 로 한 번에 새로고침한다
  users: (filter: CompanyUserFilter = {}) =>
    queryOptions({
      queryKey: ['companies', 'users', filter],
      queryFn: () => getCompanyUsers(filter),
      // 쪽·검색어를 바꾸는 동안 이전 결과를 그대로 보여 준다
      placeholderData: keepPreviousData,
    }),
  departments: () =>
    queryOptions({
      queryKey: ['companies', 'departments'],
      queryFn: () => request<{ departments: DepartmentListItem[] }>('/companies/departments'),
      select: (data) => data.departments,
    }),
}

// 직원 목록 쿼리 전체 (조건과 상관없이 새로고침할 때)
export const COMPANY_USERS_KEY = ['companies', 'users'] as const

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

// 직원 권한 변경: ADMIN 으로도 지정할 수 있지만, ADMIN 이 된 직원은 다시 바꿀 수 없다
export function updateUserType(userId: number, userType: UserLevel) {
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

// 직원 엑셀 일괄 등록 (backend/app/organizations/schemas.py 의 UserImport*)
export interface UserImportRow {
  row_number: number
  name: string
  email: string
  dept_name: string
  user_type: UserLevel | null
  errors: string[]
}

export interface UserImportPreview {
  rows: UserImportRow[]
  valid_count: number
  error_count: number
}

export interface UserImportResult {
  created_count: number
  skipped_rows: UserImportRow[]
}

function excelForm(file: File) {
  const form = new FormData()
  form.append('file', file)
  return form
}

// 샘플 양식 다운로드: 두 번째 시트에 현재 부서 목록이 들어 있다
export function downloadUserImportTemplate() {
  return requestBlob('/companies/users/import-template')
}

// 업로드 미리보기: 행별 검증 결과만 받고 저장하지 않는다
export function previewUserImport(file: File) {
  return request<UserImportPreview>('/companies/users/import/preview', {
    method: 'POST',
    body: excelForm(file),
  })
}

// 일괄 등록: 같은 파일을 다시 보내 정상 행만 등록하고, 등록된 직원에게 초대 메일이 간다
export function importUsers(file: File) {
  return request<UserImportResult>('/companies/users/import', {
    method: 'POST',
    body: excelForm(file),
  })
}

// 초대 메일 재발송: 아직 비밀번호를 정하지 않은 직원만
export function resendAccountInvitation(userId: number) {
  return request<void>(`/companies/users/${userId}/invitation`, { method: 'POST' })
}
