import { createBrowserRouter } from 'react-router'
import { RouterProvider } from 'react-router/dom'

import AppLayout from './components/layout/AppLayout'
import StandaloneLayout from './components/layout/StandaloneLayout'
import AccountInvitationPage from './pages/AccountInvitationPage'
import AdminPage from './pages/admin/AdminPage'
import AssistantPage from './pages/AssistantPage'
import AuditLogPage from './pages/AuditLogPage'
import ConnectionsPage from './pages/ConnectionsPage'
import DashboardPage from './pages/DashboardPage'
import DocumentReviewPage from './pages/document-review/DocumentReviewPage'
import DocumentsPage from './pages/DocumentsPage'
import InvitationPage from './pages/invitation/InvitationPage'
import LandingPage from './pages/landing/LandingPage'
import LoginPage from './pages/LoginPage'
import NewProjectPage from './pages/NewProjectPage'
import NotFoundPage from './pages/NotFoundPage'
import NotificationsPage from './pages/NotificationsPage'
import OverviewPage from './pages/OverviewPage'
import RouteErrorPage from './pages/RouteErrorPage'
import SettingsPage from './pages/settings/SettingsPage'
import SubmitPage from './pages/submit/SubmitPage'

const router = createBrowserRouter([
  { path: '/', element: <LandingPage />, errorElement: <RouteErrorPage /> },
  { path: '/login', element: <LoginPage />, errorElement: <RouteErrorPage /> },
  // 엑셀로 등록된 직원이 초대 메일 링크로 비밀번호를 정하는 화면 (로그인 전)
  {
    path: '/account-invitation',
    element: <AccountInvitationPage />,
    errorElement: <RouteErrorPage />,
  },
  {
    element: <AppLayout />,
    errorElement: <RouteErrorPage />,
    children: [
      {
        // 본문에서 난 오류는 사이드바·헤더를 남기고 본문 자리에만 보여 준다
        errorElement: <RouteErrorPage inLayout />,
        children: [
          { path: '/dashboard', element: <DashboardPage /> },
          { path: '/overview', element: <OverviewPage /> },
          { path: '/documents', element: <DocumentsPage /> },
          { path: '/documents/:docId', element: <DocumentReviewPage /> },
          { path: '/versions/:versionId', element: <DocumentReviewPage /> },
          { path: '/submit', element: <SubmitPage /> },
          { path: '/notifications', element: <NotificationsPage /> },
          { path: '/assistant', element: <AssistantPage /> },
          { path: '/connections', element: <ConnectionsPage /> },
          { path: '/settings', element: <SettingsPage /> },
          { path: '/audit', element: <AuditLogPage /> },
          // 프로젝트가 없는 ADMIN 은 AppLayout 이 사이드바 없는 틀로 보여 준다
          { path: '/admin', element: <AdminPage /> },
        ],
      },
    ],
  },
  // 참여 중인 프로젝트가 없어도 열려야 하는 화면
  {
    element: <StandaloneLayout />,
    errorElement: <RouteErrorPage />,
    children: [
      { path: '/projects/new', element: <NewProjectPage /> },
      { path: '/invitations/:invitationId', element: <InvitationPage /> },
    ],
  },
  { path: '*', element: <NotFoundPage /> },
])

function App() {
  return <RouterProvider router={router} />
}

export default App
