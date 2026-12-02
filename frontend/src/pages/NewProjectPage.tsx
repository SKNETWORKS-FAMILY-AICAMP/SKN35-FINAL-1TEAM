import { useQuery } from '@tanstack/react-query'
import { useState } from 'react'
import { Link, Navigate, useNavigate } from 'react-router'

import { authQueries } from '../api/auth'
import { PROJECT_CREATOR_LEVELS } from '../api/organizations'
import type { Project } from '../api/project'
import CreateProjectForm from '../components/CreateProjectForm'
import InvitePLForm from '../components/InvitePLForm'

const STEPS = ['프로젝트 만들기', 'PL 초대']

// PM 이 프로젝트를 만들고 PL 만 초대한다. 팀은 PL 이 초대를 수락하면서 직접 만든다 (기획서 4-1)
function NewProjectPage() {
  const navigate = useNavigate()
  const { data: me } = useQuery(authQueries.me())
  const [project, setProject] = useState<Omit<Project, 'my_role'> | null>(null)
  const [invitedCount, setInvitedCount] = useState(0)

  if (!me) return null
  // 어드민이 프로젝트 생성 권한을 준 등급만
  if (!PROJECT_CREATOR_LEVELS.includes(me.user_type)) return <Navigate to="/dashboard" replace />

  const step = project ? 1 : 0

  return (
    <div className="space-y-8">
      <section>
        <p className="overline">새 프로젝트</p>
        <h1 className="mt-3 text-[28px] font-light leading-tight text-foreground-50 md:text-[34px]">
          {project ? project.name : '프로젝트 만들기'}
        </h1>
        <p className="mt-2 text-body leading-relaxed text-foreground-400">
          프로젝트를 만든 사람이 PM이 됩니다. PM은 PL만 초대하고, 각 PL이 자기 팀을 만들어 팀원을
          초대합니다.
        </p>
      </section>

      <ol className="flex items-center gap-3">
        {STEPS.map((label, i) => (
          <li key={label} className="flex flex-1 items-center gap-2">
            <span
              className={`flex h-6 w-6 shrink-0 items-center justify-center rounded-full border text-caption ${i < step ? 'border-accent-500/40 bg-accent-500/15 text-accent-300' : i === step ? 'border-primary-500 bg-primary-500 text-background-950' : 'border-background-600 text-foreground-500'}`}
            >
              {i < step ? <i className="ri-check-line" /> : i + 1}
            </span>
            <span className={`text-small ${i <= step ? 'text-foreground-100' : 'text-foreground-500'}`}>
              {label}
            </span>
            {i < STEPS.length - 1 && <span className="h-px flex-1 bg-background-700/80" />}
          </li>
        ))}
      </ol>

      {!project && (
        <section className="panel p-6">
          <CreateProjectForm onCreated={setProject} />
        </section>
      )}

      {project && (
        <section className="panel space-y-4 p-6">
          <div>
            <h2 className="text-title text-foreground-50">PL 초대</h2>
            <p className="mt-1 text-small leading-relaxed text-foreground-500">
              팀을 맡을 PL을 고르세요. 초대를 받은 PL은 "참여하기"를 누르면 팀 이름·설명·키워드를
              입력해 팀을 만들고 팀원을 초대합니다.
            </p>
          </div>
          {invitedCount > 0 && (
            <p
              role="status"
              className="flex items-center gap-1.5 rounded-md border border-accent-500/30 bg-accent-500/10 px-3 py-2.5 text-small text-accent-200"
            >
              <i className="ri-mail-send-line text-body" /> PL {invitedCount}명에게 초대를
              보냈습니다.
            </p>
          )}
          <InvitePLForm
            projectId={project.project_id}
            myUserId={me.user_id}
            onInvited={(count) => setInvitedCount((n) => n + count)}
          />
          <div className="flex flex-wrap items-center justify-between gap-2 border-t border-background-700/60 pt-4">
            <Link to="/settings" className="text-small text-foreground-400 transition hover:text-foreground-100">
              조직 관리에서 나중에 초대
            </Link>
            <button
              type="button"
              onClick={() => navigate('/dashboard')}
              className="h-9 cursor-pointer whitespace-nowrap rounded-md border border-background-600/80 px-4 text-body text-foreground-200 transition hover:bg-background-800/60"
            >
              {invitedCount > 0 ? '완료' : '건너뛰기'}
            </button>
          </div>
        </section>
      )}
    </div>
  )
}

export default NewProjectPage
