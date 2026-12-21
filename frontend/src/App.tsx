import { createBrowserRouter } from 'react-router'
import { RouterProvider } from 'react-router/dom'
import { SkeletonRows } from './components/QueryState'

import AppLayout from './components/layout/AppLayout'
import StandaloneLayout from './components/layout/StandaloneLayout'
import NotFoundPage from './pages/NotFoundPage'
import RouteErrorPage from './pages/RouteErrorPage'

function RouteLoading() {
  return <main className="mx-auto max-w-4xl p-6 pt-20"><SkeletonRows rows={4} /></main>
}

const router = createBrowserRouter([
  { path: '/oauth/mcp', lazy: async () => ({ Component: (await import('./pages/McpAuthorizePage')).default }), errorElement: <RouteErrorPage />, HydrateFallback: RouteLoading },
  { path: '/', lazy: async () => ({ Component: (await import('./pages/landing/LandingPage')).default }), errorElement: <RouteErrorPage />, HydrateFallback: RouteLoading },
  { path: '/login', lazy: async () => ({ Component: (await import('./pages/LoginPage')).default }), errorElement: <RouteErrorPage />, HydrateFallback: RouteLoading },
  // 엑셀로 등록된 직원이 초대 메일 링크로 비밀번호를 정하는 화면 (로그인 전)
  {
    path: '/account-invitation',
    lazy: async () => ({ Component: (await import('./pages/AccountInvitationPage')).default }),
    errorElement: <RouteErrorPage />, HydrateFallback: RouteLoading,
  },
  {
    element: <AppLayout />,
    errorElement: <RouteErrorPage />, HydrateFallback: RouteLoading,
    children: [
      {
        // 본문에서 난 오류는 사이드바·헤더를 남기고 본문 자리에만 보여 준다
        errorElement: <RouteErrorPage inLayout />,
        children: [
          { path: '/dashboard', lazy: async () => ({ Component: (await import('./pages/DashboardPage')).default }) },
          { path: '/overview', lazy: async () => ({ Component: (await import('./pages/OverviewPage')).default }) },
          { path: '/documents', lazy: async () => ({ Component: (await import('./pages/DocumentsPage')).default }) },
          { path: '/documents/:docId', lazy: async () => ({ Component: (await import('./pages/document-review/DocumentReviewPage')).default }) },
          { path: '/versions/:versionId', lazy: async () => ({ Component: (await import('./pages/document-review/DocumentReviewPage')).default }) },
          { path: '/submit', lazy: async () => ({ Component: (await import('./pages/submit/SubmitPage')).default }) },
          { path: '/notifications', lazy: async () => ({ Component: (await import('./pages/NotificationsPage')).default }) },
          { path: '/assistant', lazy: async () => ({ Component: (await import('./pages/AssistantPage')).default }) },
          { path: '/connections', lazy: async () => ({ Component: (await import('./pages/ConnectionsPage')).default }) },
          { path: '/settings', lazy: async () => ({ Component: (await import('./pages/settings/SettingsPage')).default }) },
          { path: '/audit', lazy: async () => ({ Component: (await import('./pages/AuditLogPage')).default }) },
          // 프로젝트가 없는 ADMIN 은 AppLayout 이 사이드바 없는 틀로 보여 준다
          { path: '/admin', lazy: async () => ({ Component: (await import('./pages/admin/AdminPage')).default }) },
        ],
      },
    ],
  },
  // 참여 중인 프로젝트가 없어도 열려야 하는 화면
  {
    element: <StandaloneLayout />,
    errorElement: <RouteErrorPage />, HydrateFallback: RouteLoading,
    children: [
      { path: '/projects/new', lazy: async () => ({ Component: (await import('./pages/NewProjectPage')).default }) },
      { path: '/invitations/:invitationId', lazy: async () => ({ Component: (await import('./pages/invitation/InvitationPage')).default }) },
    ],
  },
  { path: '*', element: <NotFoundPage /> },
])

function App() {
  return <RouterProvider router={router} />
}

export default App
