import { useQuery } from '@tanstack/react-query'
import { Navigate } from 'react-router'

import { authQueries } from '../../api/auth'
import Toast from '../../components/Toast'
import { useToast } from '../../hooks/useToast'
import CompanyInfoPanel from './CompanyInfoPanel'
import DepartmentManager from './DepartmentManager'
import EmployeeImport from './EmployeeImport'
import EmployeeTable from './EmployeeTable'

// 회사 관리: ADMIN 전용. 다른 화면처럼 사이드바 안에서 열고, 프로젝트가 없으면 AppLayout 이 사이드바 없이 보여 준다
function AdminPage() {
  const { data: me } = useQuery(authQueries.me())
  const toast = useToast()

  if (!me) return null
  if (me.user_type !== 'ADMIN') return <Navigate to="/dashboard" replace />

  return (
    <div className="mx-auto w-full max-w-[1120px] space-y-12 pb-16">
      <section className="animate-fade-up">
        <p className="overline">회사 관리</p>
        <h1 className="mt-3 text-[28px] font-light leading-tight text-foreground-50 md:text-[34px]">
          회사 · 부서 · 직원
        </h1>
      </section>

      <section className="space-y-4">
        <h2 className="text-heading text-foreground-50">회사 정보</h2>
        <CompanyInfoPanel onNotify={toast.show} />
      </section>

      <section className="space-y-4">
        <h2 className="text-heading text-foreground-50">부서</h2>
        <DepartmentManager onNotify={toast.show} />
      </section>

      <section className="space-y-4">
        <h2 className="text-heading text-foreground-50">직원 일괄 등록</h2>
        <EmployeeImport onNotify={toast.show} />
      </section>

      <section className="space-y-4">
        <h2 className="text-heading text-foreground-50">직원</h2>
        <EmployeeTable myUserId={me.user_id} onNotify={toast.show} />
      </section>

      <Toast message={toast.message} />
    </div>
  )
}

export default AdminPage
