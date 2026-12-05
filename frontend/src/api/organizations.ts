import { queryOptions } from '@tanstack/react-query'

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
