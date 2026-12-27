# AWS 탄력적 IP HTTPS 배포 (Nginx + Certbot)

> 이전 HTTPS 배포 구성의 기록입니다. 현재 운영 Compose와 프론트 이미지는 HTTP 방식으로 복원되었으므로 아래 발급·갱신 명령은 현재 구성에 적용하지 않습니다. 현재 실행 방법은 [HTTP + ngrok 배포 가이드](deployment-http.md)를 참고하세요. HTTPS 관련 템플릿과 테스트는 참고용으로 보관합니다.

운영 주소는 **https://15.164.142.164** 이다. Caddy는 사용하지 않는다.
구조: 브라우저 → Nginx(443) → backend(8000). HTTP 80은 ACME 인증과 HTTPS 전환에 사용한다.
코드 준비와 실제 공개 인증서 발급은 별개다. EC2에서 아래 최초 발급을 실행해야 한다.

## 전제 조건

- 탄력적 IP `15.164.142.164`가 대상 EC2에 연결되어 있어야 한다.
- EC2 보안 그룹 및 OS 방화벽에서 TCP 80, 443을 허용한다. 갱신 때도 80을 유지한다.
- SSH 22는 관리자 주소로 제한하고 backend 8000, DB 5432, Redis 6379는 공개하지 않는다.
- 외부 DNS 조회 및 인증기관 HTTPS 통신이 가능해야 한다.
- EC2에 Docker Compose v2, bash, python3, curl, systemd가 필요하다.
- 호스트 Nginx/Apache 및 이전 Caddy 등 다른 서비스가 80/443을 점유하지 않아야 한다.

## 환경변수와 보관

기존 `.env`의 DB/API 비밀값은 유지한다. `CADDY_DOMAIN`은 더 이상 사용하지 않는다.
운영 IP 기본값은 코드에 지정되어 있고, 필요할 때만 서버 `.env`에서 덮어쓴다.

```dotenv
PUBLIC_IP=15.164.142.164
```

운영 Compose가 backend의 다음 항목을 덮어쓰므로 로컬 `.env`는 개발용 값을 유지해도 된다.

```dotenv
COOKIE_SECURE=true
FRONTEND_URL=https://15.164.142.164
CORS_ORIGINS=["https://15.164.142.164"]
MCP_PUBLIC_BASE_URL=https://15.164.142.164
MCP_ALLOWED_HOSTS=15.164.142.164
MCP_ALLOWED_ORIGINS=https://15.164.142.164
FORWARDED_ALLOW_IPS=*
```

프록시 헤더 신뢰 설정은 backend가 외부 비공개인 관리되는 Docker 네트워크를 전제로 한다.
인증서·ACME 계정은 `letsencrypt` 볼륨에, 인증 파일은 `acme_webroot` 볼륨에 보관한다.
개인 키를 Git에 추가하지 않는다. **운영에서 `docker compose down -v`를 실행하지 않는다.**
다른 Origin을 요구하는 MCP 클라이언트는 허용 목록에 명시적으로 추가하고 실제 연동을 검증한다.

## 최초 배포와 공개 인증서 발급

Certbot은 IP 인증서 webroot 지원이 있는 **v5.4.0**으로 고정했다.
IP 인증서는 `shortlived` 프로필이 필요하다. 약 6일 만료이므로 반드시 자동 갱신을 설치한다.
`--nginx` 설치 플러그인을 사용하지 않고 Nginx가 webroot 인증 파일을 제공한다.

EC2에서 아래를 실행한다. 연락용 이메일은 실제 주소로 바꾼다.

```bash
cd ~/SKN35-FINAL-1TEAM
git pull origin main
docker compose -f docker-compose.prod.yml config --quiet

# 이전 Caddy Compose를 실제 실행한 적이 있는 경우에만:
# docker stop company-brain-caddy-1

docker compose -f docker-compose.prod.yml up -d --build
docker compose -f docker-compose.prod.yml exec -T frontend nginx -t

# staging으로 발급 경로 점검 (인증서를 저장하지 않음)
bash scripts/https.sh check admin@example.com

# 공개 인증서 실제 발급 및 Nginx HTTPS 활성화
bash scripts/https.sh issue admin@example.com

# 공개 CA 검증을 생략하지 않는 외부 HTTPS 확인
bash scripts/https.sh status
```

인증서가 없을 때는 Nginx가 ACME 인증 경로만 제공하고 나머지 앱 요청에는 503을 반환한다.
처음 배포와 발급 사이에는 기존 HTTP 서비스가 중단된다. 발급 실패 시 503 상태를 유지하므로 점검 시간을 확보한다.
인증서 생성 후 스크립트가 설정 생성 → `nginx -t` → reload를 수행한다.
기존 Caddy 컨테이너를 중지했다면 검증 후 해당 컨테이너만 제거할 수 있으며, 기존 볼륨을 일괄 삭제하지 않는다.

최초 발급은 EC2에서 수동 수행한다. main 배포 workflow는 이미 인증서가 있는 운영 환경을 대상으로 한다.
인증서 없이 workflow를 실행하면 bootstrap은 시작되지만 최종 HTTPS 상태 검사에서 실패한다.

## 자동 갱신 (필수)

최초 발급 및 HTTPS 상태 확인이 끝난 뒤 실행한다.

```bash
sudo bash scripts/install-https-timer.sh
bash scripts/https.sh renew-test
sudo systemctl start company-brain-cert-renew.service
sudo systemctl list-timers company-brain-cert-renew.timer
sudo journalctl -u company-brain-cert-renew.service -n 100 --no-pager
```

타이머는 6시간마다 Certbot의 갱신 필요 여부를 확인하며, 성공 후 Nginx가 인증서를 다시 읽게 한다.
실패하면 작업이 비정상 종료되므로 journal 로그와 인증서 만료를 모니터링한다.
EC2 재부팅 후 Docker와 Compose 서비스가 정상 복구되는지도 확인한다.
저장소를 다른 경로로 옮겼다면 타이머 설치 스크립트를 다시 실행한다.
갱신 중 수동 발급이나 다른 갱신 작업을 동시에 실행하지 않는다 (Certbot 잠금 충돌 방지).

## 운영 검증

```bash
curl -I http://15.164.142.164
curl -I https://15.164.142.164
curl https://15.164.142.164/.well-known/oauth-authorization-server
```

- HTTP는 고정 IP의 HTTPS 주소로 308 전환해야 한다. 인증 경로는 HTTP에서 계속 접근 가능해야 한다.
- 공개 HTTPS 확인 시 `-k`를 사용하지 않는다.
- 브라우저 로그인, refresh 쿠키의 Secure 속성, 새로고침, 로그아웃을 확인한다.
- 알림 wss, 업로드/다운로드, 분석/스트리밍 및 외부 MCP OAuth를 확인한다.
- MCP issuer/resource와 초대 메일 링크가 IP HTTPS 주소인지 확인한다. 기존 메일 링크는 재발송한다.
- 외부 클라이언트 자체의 IP URL 제한 여부는 해당 클라이언트에서 별도로 확인한다.

## 로컬 검증

```bash
python tests/deployment/test_https.py
```

실제 운영 Nginx 설정으로 bootstrap 503, ACME 파일 제공, HTTPS 전환, IP SAN 인증서 검증,
API/MCP 프록시, 전달 헤더 덮어쓰기, SPA fallback 및 OAuth 보안 헤더를 검사한다.
테스트는 루프백 포트 18080/18443과 격리된 볼륨을 사용하고 종료 시 전용 테스트 리소스만 제거한다.
로컬 fixture 인증서는 테스트용이며 공개 인증서가 아니다. AWS나 Let’s Encrypt에 접속하지 않는다.
실제 DB·로그인·웹소켓·공개 CA 발급·systemd 실행은 운영 환경에서 별도 검증한다.

## 변경 파일

- `docker-compose.prod.yml`: Caddy 제거, Nginx 80/443 및 인증서 볼륨, Certbot 도구 서비스.
- `frontend/nginx.conf`: 기존 로컬 HTTP 설정 복원.
- `frontend/nginx.locations.conf`: 기존 앱 라우팅을 운영 TLS에서도 재사용.
- `frontend/nginx.https.conf.template`, `nginx.bootstrap.conf`, `configure-https.sh`: 최초 발급과 TLS 설정.
- `frontend/Dockerfile`: 시작 시 인증서 유무에 맞춰 Nginx 설정을 선택.
- `scripts/https.sh`, `install-https-timer.sh`: 발급·갱신·검증 및 systemd 설치.
- `.github/workflows/deploy.yml`: Caddy 명령 제거, HTTPS 상태 확인.

공식 안내: https://letsencrypt.org/2026/03/11/shorter-certs-certbot
Certbot 갱신: https://eff-certbot.readthedocs.io/en/stable/using.html#renewing-certificates
