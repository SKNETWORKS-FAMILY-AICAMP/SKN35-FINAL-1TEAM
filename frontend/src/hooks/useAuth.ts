import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query'
import { useEffect, useSyncExternalStore } from 'react'
import { useNavigate } from 'react-router'

import { authQueries, login, logout, type LoginRequest } from '../api/auth'
import { ApiError, tokenStorage } from '../api/client'
import { PROJECT_ROLE_LABEL, projectQueries, type Project } from '../api/project'

const PROJECT_KEY = 'currentProjectId'
let selectedProjectId: number | null = null
const projectListeners = new Set<() => void>()

function readSelectedProjectId() {
  try { return Number(localStorage.getItem(PROJECT_KEY)) || selectedProjectId } catch { return selectedProjectId }
}

function subscribeSelectedProject(listener: () => void) {
  projectListeners.add(listener)
  return () => { projectListeners.delete(listener) }
}

// 프로젝트를 바꾸면 이 값을 쓰는 화면이 모두 다시 그려진다 (한 화면만 이전 프로젝트로 남지 않게)
const useSelectedProjectId = () => useSyncExternalStore(subscribeSelectedProject, readSelectedProjectId)

function pickProject(projects: Project[], savedId: number | null) {
  return (
    projects.find((p) => p.project_id === savedId) ??
    projects.find((p) => p.status === 'START') ??
    projects[0]
  )
}

// 랜딩처럼 로그인 전 화면에서 "이미 로그인했는지"만 본다 (토큰이 만료됐으면 대시보드가 로그인으로 보낸다)
export const hasSession = () => !!tokenStorage.get()

// 로그인 사용자 · 현재 프로젝트 · 내 팀을 한 번에 불러온다. AppLayout 이 이 결과로 화면을 막는다
export function useSession() {
  const hasToken = !!tokenStorage.get()
  const me = useQuery({ ...authQueries.me(), enabled: hasToken })
  const projects = useQuery({ ...projectQueries.list(), enabled: me.isSuccess })
  const selectedId = useSelectedProjectId()
  const project = projects.data && pickProject(projects.data, selectedId)
  const detail = useQuery({
    ...projectQueries.detail(project?.project_id ?? 0),
    enabled: !!project,
  })
  const teams = useQuery({
    ...projectQueries.teams(project?.project_id ?? 0),
    enabled: !!project,
  })

  const expired = hasToken && me.error instanceof ApiError && me.error.status === 401

  return {
    unauthenticated: !hasToken || expired,
    // 로그인해 있다가 끊긴 경우. 처음 방문·직접 로그아웃과 구분해 로그인 화면에 이유를 알린다
    expired,
    error: me.error ?? projects.error ?? detail.error ?? teams.error,
    retry: () => {
      if (me.isError) void me.refetch()
      if (projects.isError) void projects.refetch()
      if (detail.isError) void detail.refetch()
      if (teams.isError) void teams.refetch()
    },
    noProject: projects.isSuccess && !project,
    ready: me.isSuccess && detail.isSuccess && teams.isSuccess,
  }
}

// AppLayout 안에서만 쓴다 (useSession 이 불러온 캐시를 읽는다)
export function useCurrentUser() {
  const { data: user } = useQuery(authQueries.me())
  const { data: projects = [] } = useQuery(projectQueries.list())
  const selectedId = useSelectedProjectId()
  const projectId = pickProject(projects, selectedId)?.project_id ?? 0
  const { data: project } = useQuery(projectQueries.detail(projectId))
  const { data: teams = [] } = useQuery(projectQueries.teams(projectId))

  if (!user || !project) throw new Error('useCurrentUser must be used inside AppLayout')

  const team = teams.find((t) => t.project_team_id === project.my_project_team_id)
  const isPM = project.my_role === 'PM'
  const isPL = project.my_role === 'PL'
  // PMO 팀은 PM 과 함께 프로젝트 전체 현황을 본다 (기획서 4-1)
  const isPMO = team?.name === 'PMO'
  // PM·PL 은 승인권자 (제출자가 PM 과 자기 팀 PL 중 1명을 고른다)
  const canApprove = isPM || isPL

  return {
    user,
    project,
    projects,
    teams,
    teamName: team?.name ?? '소속 팀 없음',
    roleLabel: PROJECT_ROLE_LABEL[project.my_role],
    // 계정 줄 표시용: 팀이 있으면 "팀 · 역할", 없으면(PM 등) 역할만
    memberLabel: team
      ? `${team.name} · ${PROJECT_ROLE_LABEL[project.my_role]}`
      : PROJECT_ROLE_LABEL[project.my_role],
    isPM,
    isPL,
    // 화면 노출 기준. 실제 권한 판정은 백엔드가 한다
    can: {
      approve: canApprove,
      // PM·PL 은 자기 문서를 바로 승인한다 ("자기 승인")
      selfApprove: isPM || isPL,
      respond: !!team,
      invitePL: isPM,
      viewOverview: isPM || isPMO,
      viewAudit: isPM || isPMO || isPL,
      // 문서별 승인 설정: PM 은 모든 문서, PL 은 자기 팀 문서
      setApprovalPolicy: (docTeam: string) => isPM || (isPL && docTeam === team?.name),
    },
  }
}

// 로그아웃 뒤 브라우저 뒤로 가기: 브라우저가 저장해 둔 화면(bfcache)을 그대로 되살리면
// 로그인 확인을 거치지 않아 이전 내용이 보인다. 되살아난 화면에 토큰이 없으면 로그인으로 보낸다
export function useRestoredPageGuard() {
  useEffect(() => {
    const onPageShow = (e: PageTransitionEvent) => {
      if (e.persisted && !tokenStorage.get()) window.location.replace('/login')
    }
    window.addEventListener('pageshow', onPageShow)
    return () => window.removeEventListener('pageshow', onPageShow)
  }, [])
}

export function useSelectProject() {
  const queryClient = useQueryClient()

  return (projectId: number) => {
    selectedProjectId = projectId
    try { localStorage.setItem(PROJECT_KEY, String(projectId)) } catch { /* 현재 선택 유지 */ }
    projectListeners.forEach((notify) => notify())
    queryClient.invalidateQueries({ predicate: (q) => q.queryKey[0] !== 'me' })
  }
}

// AppLayout 안에서 프로젝트를 바꿀 때 쓴다. 새 프로젝트 정보를 먼저 받아 두고 전환한다
// (없는 채로 바꾸면 useCurrentUser 가 오류를 낸다). 받지 못하면 전환하지 않고 오류를 던진다
export function useSwitchProject() {
  const queryClient = useQueryClient()
  const selectProject = useSelectProject()

  return async (projectId: number) => {
    await Promise.all([
      queryClient.fetchQuery(projectQueries.detail(projectId)),
      queryClient.fetchQuery(projectQueries.teams(projectId)),
    ])
    selectProject(projectId)
  }
}

export function useLogin() {
  const queryClient = useQueryClient()

  return useMutation({
    mutationFn: (body: LoginRequest) => login(body),
    onSuccess: ({ access_token }) => {
      // 이전 사용자의 캐시가 남지 않도록 비운다
      queryClient.clear()
      tokenStorage.set(access_token)
    },
  })
}

export function useLogout() {
  const queryClient = useQueryClient()
  const navigate = useNavigate()

  return () => {
    tokenStorage.clear()
    void logout()
    queryClient.clear()
    navigate('/login', { replace: true })
  }
}
