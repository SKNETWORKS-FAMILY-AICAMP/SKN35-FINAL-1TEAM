#!/usr/bin/env bash
# EC2 프로젝트 루트에서 실행. private key를 호스트/저장소에 복사하지 않는다.
set -euo pipefail
cd "$(dirname "${BASH_SOURCE[0]}")/.."
dc=(docker compose -f docker-compose.prod.yml)
# Compose가 .env/default에서 해석한 주소를 사용 (셸의 env 파일 source 금지).
public_ip=$("${dc[@]}" config --format json | python3 -c \
  'import json,sys,ipaddress; v=json.load(sys.stdin)["services"]["frontend"]["environment"]["PUBLIC_IP"]; print(ipaddress.IPv4Address(v))')

reload_nginx() {
    "${dc[@]}" exec -T frontend sh /opt/nginx/configure-https.sh
    "${dc[@]}" exec -T frontend nginx -t
    "${dc[@]}" exec -T frontend nginx -s reload
}

case "${1:-status}" in
    check|issue)
        : "${2:?Usage: bash scripts/https.sh check|issue admin@example.com}"
        options=()
        if [ "$1" = check ]; then options+=(--dry-run); fi
        "${dc[@]}" run --rm --no-deps certbot certonly \
            --non-interactive --agree-tos --email "$2" \
            --webroot --webroot-path /var/www/certbot \
            --preferred-profile shortlived --ip-address "$public_ip" \
            --cert-name public-ip "${options[@]}"
        if [ "$1" = issue ]; then reload_nginx; fi
        ;;
    renew)
        "${dc[@]}" run --rm --no-deps certbot renew --cert-name public-ip --non-interactive
        # no-op 갱신도 reload는 안전하다. 실패한 갱신은 set -e로 여기까지 오지 않는다.
        reload_nginx
        ;;
    renew-test)
        "${dc[@]}" run --rm --no-deps certbot renew --cert-name public-ip --dry-run
        ;;
    status)
        "${dc[@]}" exec -T frontend test -s /etc/letsencrypt/live/public-ip/fullchain.pem
        "${dc[@]}" exec -T frontend nginx -t
        curl --fail --silent --show-error --head --max-time 20 "https://${public_ip}/"
        ;;
    *) echo 'Usage: bash scripts/https.sh {check EMAIL|issue EMAIL|renew|renew-test|status}' >&2; exit 2 ;;
esac
