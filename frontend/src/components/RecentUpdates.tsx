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
      <div className="flex items-center justify-between gap-3">
        <h2 className="text-subtitle font-medium text-foreground-50">최근 업데이트</h2>
        <Link
          to="/documents"
          className="flex cursor-pointer items-center gap-0.5 whitespace-nowrap text-small text-foreground-400 transition hover:text-primary-300"
        >
          전체 보기 <i className="ri-arrow-right-s-line" />
        </Link>
      </div>
      {recent.length === 0 ? (
        <p className="mt-4 text-body text-foreground-500">승인된 문서가 없습니다.</p>
      ) : (
        <ul className="mt-2">
          {recent.map((doc) => (
            <li key={doc.id} className="border-b border-background-800/70 last:border-0">
              <Link
                to={documentPath(doc)}
                className="group flex cursor-pointer items-center justify-between gap-4 py-3"
              >
                <span className="min-w-0">
                  <span className="block truncate text-body text-foreground-100 transition group-hover:text-primary-200">
                    {doc.name} <span className="text-foreground-600">v{doc.version}</span>
                  </span>
                  <span className="mt-0.5 block truncate text-small text-foreground-500">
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
