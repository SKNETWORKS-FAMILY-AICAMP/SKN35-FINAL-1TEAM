import { queryOptions } from '@tanstack/react-query'

import { expect, invalidResponse, isRecord, request, waitForRefresh } from './client'
import type { CompanyUser, Department } from './organizations'

// backend/app/auth/schemas.py 의 password Field(min_length=8, max_length=128)
export const MIN_PASSWORD_LENGTH = 8
export const MAX_PASSWORD_LENGTH = 128

// backend/app/auth/schemas.py 의 LoginRequest, TokenResponse
export interface LoginRequest {
  email: string
  password: string
}

export interface TokenResponse {
  access_token: string
  token_type: string
}

let loggingOut: Promise<void> | null = null

export async function login(body: LoginRequest) {
  await loggingOut
  const result = await request<TokenResponse>('/auth/login', {
    method: 'POST',
    body: JSON.stringify(body),
  })
  if (!result || typeof result.access_token !== 'string' || !result.access_token.trim()) throw invalidResponse()
  return result
}

export function logout() {
  loggingOut ??= waitForRefresh().then(() => request<void>('/auth/logout', { method: 'POST' }))
    .catch(() => undefined).finally(() => { loggingOut = null })
  return loggingOut
}

// backend/app/auth/schemas.py 의 가입 관련 요청·응답
export type VerificationPurpose = 'COMPANY_REGISTER' | 'EMPLOYEE_SIGNUP'

export interface EmailVerificationConfirmResponse {
  verification_token: string
  email: string
  purpose: VerificationPurpose
  company_name: string | null
  // 직원 가입일 때만 채워진다
  departments: Department[]
}

export interface SignupRequest {
  verification_token: string
  password: string
  name: string
  dept_id: number
}

export interface CompanyRegisterRequest {
  verification_token: string
  name: string
  password: string
}

export function sendCompanyVerification(companyName: string, email: string) {
  return request<void>('/auth/company-email-verifications', {
    method: 'POST',
    body: JSON.stringify({ company_name: companyName, email }),
  })
}

export function sendEmployeeVerification(email: string) {
  return request<void>('/auth/email-verifications', {
    method: 'POST',
    body: JSON.stringify({ email }),
  })
}

export function confirmEmailVerification(email: string, code: string) {
  return request<EmailVerificationConfirmResponse>('/auth/email-verifications/confirm', {
    method: 'POST',
    body: JSON.stringify({ email, code }),
  })
}

export function signup(body: SignupRequest) {
  return request<unknown>('/auth/signup', { method: 'POST', body: JSON.stringify(body) })
}

// 엑셀로 등록된 직원의 비밀번호 설정 (backend/app/auth/schemas.py 의 AccountInvitation*)
export interface AccountInvitation {
  email: string
  name: string
  company_name: string | null
  dept_name: string | null
}

export function verifyAccountInvitation(token: string) {
  return request<AccountInvitation>('/auth/account-invitations/verify', {
    method: 'POST',
    body: JSON.stringify({ token }),
  })
}

export function acceptAccountInvitation(token: string, password: string) {
  return request<void>('/auth/account-invitations/accept', {
    method: 'POST',
    body: JSON.stringify({ token, password }),
  })
}

export function companySignup(body: CompanyRegisterRequest) {
  return request<unknown>('/auth/company-signup', { method: 'POST', body: JSON.stringify(body) })
}

// 로그인 사용자 본인 (backend GET /users/me)
function fetchMe() {
  return request<unknown>('/users/me').then((value) => expect(value, (item): item is CompanyUser => isRecord(item) &&
    typeof item.user_id === 'number' && typeof item.name === 'string' && typeof item.email === 'string' &&
    ['LIMITED', 'MANAGER', 'ADMIN'].some((level) => level === item.user_type) &&
    ['INVITED', 'ACTIVE'].some((status) => status === item.status)))
}

export const authQueries = {
  me: () =>
    queryOptions({
      queryKey: ['me'],
      queryFn: fetchMe,
      staleTime: Infinity,
      retry: false,
    }),
}
