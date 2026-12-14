import { isRouteErrorResponse, Link, useRouteError } from 'react-router'

interface RouteErrorPageProps {
  inLayout?: boolean // 앱 틀(사이드바·헤더) 안에서 본문만 대신할 때
}

// 화면을 그리다 오류가 나면 흰 화면 대신 보여 준다 (라우터 errorElement)
function RouteErrorPage({ inLayout = false }: RouteErrorPageProps) {
  const error = useRouteError()
  const detail = isRouteErrorResponse(error)
    ? `${error.status} ${error.statusText}`
    : error instanceof Error
      ? error.message
      : String(error)

  return (
    <div
      role="alert"
      className={`flex flex-col items-center justify-center px-4 text-center ${inLayout ? 'py-24' : 'min-h-screen'}`}
    >
      <span className="flex h-12 w-12 items-center justify-center rounded-full border border-red-400/30 text-red-300">
        <i className="ri-error-warning-line text-xl" />
      </span>
      <h1 className="mt-5 text-[24px] font-light text-foreground-50">
        화면을 표시하지 못했습니다
      </h1>
      <p className="mt-2 max-w-md text-body text-foreground-400">
        일시적인 문제일 수 있습니다. 다시 시도해도 같으면 관리자에게 아래 내용을 알려 주세요.
      </p>
      {import.meta.env.DEV && (
        <p className="mt-3 max-w-xl break-all text-caption text-foreground-600">{detail}</p>
      )}
      <div className="mt-7 flex flex-wrap justify-center gap-2">
        <button
          type="button"
          // 배포 직후 옛 화면 조각(chunk)을 못 찾는 오류도 새로고침으로 풀린다
          onClick={() => window.location.reload()}
          className="flex h-10 cursor-pointer items-center rounded-md bg-foreground-50 px-4 text-body font-medium text-background-950 transition hover:bg-foreground-100"
        >
          다시 시도
        </button>
        <Link
          to="/dashboard"
          className="flex h-10 items-center rounded-md border border-background-600/80 px-4 text-body text-foreground-200 transition hover:bg-background-800/60"
        >
          대시보드로 이동
        </Link>
      </div>
    </div>
  )
}

export default RouteErrorPage
