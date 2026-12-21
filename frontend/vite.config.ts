import tailwindcss from '@tailwindcss/vite'
import react from '@vitejs/plugin-react'
import { defineConfig, loadEnv } from 'vite'
import { fileURLToPath } from 'node:url'

// https://vite.dev/config/
// .env 는 저장소 루트 하나로 관리한다 (브라우저에는 VITE_ 로 시작하는 값만 들어간다)
const ENV_DIR = fileURLToPath(new URL('..', import.meta.url))

export default defineConfig(({ mode }) => {
  const env = loadEnv(mode, ENV_DIR, ['VITE_', 'MCP_PUBLIC_BASE_URL'])

  return {
    envDir: ENV_DIR,
    plugins: [react(), tailwindcss(), {
      name: 'mcp-consent-headers',
      configureServer(server) {
        server.middlewares.use((req, res, next) => {
          if (req.url?.split('?')[0] === '/oauth/mcp') {
            res.setHeader('Cache-Control', 'no-store')
            res.setHeader('Referrer-Policy', 'no-referrer')
            res.setHeader('Content-Security-Policy', "frame-ancestors 'none'; base-uri 'self'")
          }
          next()
        })
      },
    }],
    server: {
      allowedHosts: env.MCP_PUBLIC_BASE_URL ? [new URL(env.MCP_PUBLIC_BASE_URL).hostname] : [],
      // 같은 출처로 요청해야 refresh 쿠키(HttpOnly)가 함께 전달된다
      proxy: {
        // ws: 알림 웹소켓(/api/v1/notifications/ws)도 같은 백엔드로 넘긴다
        '/api': { target: env.VITE_API_PROXY_TARGET || 'http://localhost:8000', ws: true },
        // MCP 프로토콜(/mcp/protocol/)과 HTTP API(/mcp/files/ 등)를 함께 전달한다.
        '/mcp': { target: env.VITE_API_PROXY_TARGET || 'http://localhost:8000' },
        '/.well-known': { target: env.VITE_API_PROXY_TARGET || 'http://localhost:8000' },
      },
    },
  }
})
