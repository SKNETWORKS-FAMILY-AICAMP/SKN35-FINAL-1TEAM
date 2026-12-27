# HTTP + ngrok 배포

구조: MCP 클라이언트 → ngrok 공개 HTTPS 주소 → Nginx HTTP 80 → backend 8000.
웹 서비스는 `http://<EC2 IP>`로 직접 접속할 수 있다. 운영 Compose는 80 포트만 공개하며 인증서 없이 앱을 제공한다.
MCP OAuth의 공개 주소는 ngrok HTTPS 주소를 사용한다.

## 환경변수

EC2의 기존 `.env`에서 DB/API 비밀값은 유지하고 다음 항목을 수정한다.
`example.ngrok-free.app`은 실제 ngrok 호스트로, `15.164.142.164`는 서버 IP로 바꾼다.

```dotenv
COOKIE_SECURE=false
FRONTEND_URL=http://15.164.142.164
CORS_ORIGINS=["http://15.164.142.164","https://example.ngrok-free.app"]
MCP_PUBLIC_BASE_URL=https://example.ngrok-free.app
MCP_ALLOWED_HOSTS=example.ngrok-free.app
MCP_ALLOWED_ORIGINS=https://example.ngrok-free.app
```

Compose는 위 값을 `.env`에서 그대로 전달한다. 이전 HTTPS 주소가 남아 있다면 반드시 수정한다.
`PUBLIC_IP`와 `HTTPS_ENABLED`는 현재 배포에서 사용하지 않는다.
웹도 ngrok 주소로만 사용한다면 `FRONTEND_URL`을 해당 HTTPS origin으로 지정하고 `COOKIE_SECURE=true`로 설정할 수 있다.

## 실행 및 기존 HTTPS 배포 전환

인증서 자동 갱신 타이머를 설치했던 서버에서는 먼저 중지한다. 설치한 경우에만 실행한다.

```bash
sudo systemctl disable --now company-brain-cert-renew.timer
sudo systemctl stop company-brain-cert-renew.service
```

EC2 프로젝트 루트에서 실행한다.

```bash
docker compose -f docker-compose.prod.yml config --quiet
docker compose -f docker-compose.prod.yml up -d --build
docker compose -f docker-compose.prod.yml exec -T frontend nginx -t
curl --fail --head http://127.0.0.1/

# EC2에서 별도 터미널로 실행하고 유지한다.
ngrok http 80
```

ngrok에 표시된 HTTPS origin을 `.env`에 반영한 뒤 백엔드를 재생성한다.

```bash
docker compose -f docker-compose.prod.yml up -d --force-recreate backend
```

ngrok 주소가 바뀔 때마다 공개 주소·Host·Origin·CORS 설정을 함께 수정하고 백엔드를 재생성한다.
ngrok은 React 인증 화면과 API를 함께 제공하는 프론트 Nginx 80으로 연결한다.
로컬 Vite 개발 환경에서는 `ngrok http 5173`을 사용한다.
이전 인증서 볼륨과 앱 데이터는 삭제할 필요가 없다. `down -v`는 실행하지 않는다.

## 연결 확인

```bash
curl --fail https://example.ngrok-free.app/.well-known/oauth-authorization-server/mcp/oauth
```

응답의 issuer와 인증·토큰 엔드포인트가 ngrok 주소인지 확인한다.
MCP 플러그인에는 `https://example.ngrok-free.app/mcp/protocol/`을 등록한다.
웹 로그인, `/oauth/mcp` 승인 화면, MCP 연결 및 업로드는 실제 클라이언트에서 확인한다.
