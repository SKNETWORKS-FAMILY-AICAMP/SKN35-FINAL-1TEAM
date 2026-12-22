#!/bin/sh
set -eu

# 로컬 HTTP 이미지는 기존 nginx.conf를 그대로 사용한다.
[ "${HTTPS_ENABLED:-false}" = "true" ] || exit 0
: "${PUBLIC_IP:?PUBLIC_IP is required}"
# envsubst에 허용한 변수만 전달한다. Nginx의 $scheme/$request_uri 등은 유지.
if [ -s /etc/letsencrypt/live/public-ip/fullchain.pem ] && \
   [ -s /etc/letsencrypt/live/public-ip/privkey.pem ]; then
    envsubst '${PUBLIC_IP}' < /opt/nginx/nginx.https.conf.template > /etc/nginx/conf.d/default.conf
    echo "HTTPS configuration enabled for ${PUBLIC_IP}"
else
    cp /opt/nginx/nginx.bootstrap.conf /etc/nginx/conf.d/default.conf
    echo "Certificate missing: ACME bootstrap only; application returns 503 until issuance" >&2
fi
