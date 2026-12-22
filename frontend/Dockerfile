# 프론트엔드 배포 이미지 — 빌드 결과(dist)를 nginx 로 서빙, /api 는 백엔드로 넘김

FROM node:24-bookworm-slim AS build
WORKDIR /app
COPY package.json package-lock.json ./
RUN npm ci --no-audit --no-fund
COPY . .
RUN npm run build

FROM nginx:1.28-alpine
COPY nginx.conf /etc/nginx/conf.d/default.conf
COPY nginx.locations.conf /etc/nginx/snippets/app-locations.conf
COPY nginx.https.conf.template nginx.bootstrap.conf /opt/nginx/
COPY configure-https.sh /opt/nginx/configure-https.sh
RUN printf '#!/bin/sh\nexec sh /opt/nginx/configure-https.sh\n' > /docker-entrypoint.d/40-configure-https.sh \
    && chmod +x /docker-entrypoint.d/40-configure-https.sh
COPY --from=build /app/dist /usr/share/nginx/html
EXPOSE 80 443
