import { useQuery } from '@tanstack/react-query'
import { Link } from 'react-router'

import { documentPath, documentQueries } from '../api/documents'

interface RecentUpdatesProps {
  projectId: number
  limit?: number
  className?: string
}

// 최근 HEAD 반영 문서 (GET /documents 의 updatedAt 순).
// PM·PMO 는 승인권자로 지정된 건만 알림을 받고, 나머지 변경은 여기서 본다 (알림 피로 방지)
function RecentUpdates({ projectId, limit = 5, className = '' }: RecentUpdatesProps) {
  const { data: documents = [] } = useQuery(documentQueries.list(projectId))
  const recent = [...documents]
    .sort((a, b) => b.updatedAtTime - a.updatedAtTime)
    .slice(0, limit)

  return (
    <section className={className}>
      <div className="flex items-baseline justify-between gap-3">
        <h2 className="text-title font-normal tracking-[-0.02em] text-foreground-50">
          최근 업데이트
        </h2>
        <span className="text-small text-foreground-500">최근 {recent.length}건</span>
      </div>
      {recent.length === 0 ? (
        <p className="mt-3 text-body text-foreground-500">아직 승인된 문서가 없습니다.</p>
      ) : (
        <ul className="mt-3">
          {recent.map((doc) => (
            <li key={doc.id} className="border-b border-background-800/70 last:border-0">
              <Link
                to={documentPath(doc)}
                className="flex cursor-pointer items-center justify-between gap-4 py-4 transition hover:text-primary-200"
              >
                <span className="min-w-0">
                  <span className="block truncate text-lead text-foreground-200">
                    {doc.name} <span className="text-foreground-600">v{doc.version}</span>
                  </span>
                  <span className="mt-1 block truncate text-small text-foreground-600">
                    {doc.team} · {doc.updatedAt}
                    {doc.summary && ` · ${doc.summary}`}
                  </span>
                </span>
                <i className="ri-arrow-right-s-line shrink-0 text-subtitle text-foreground-600" />
              </Link>
            </li>
          ))}
        </ul>
      )}
    </section>
  )
}

export default RecentUpdates
