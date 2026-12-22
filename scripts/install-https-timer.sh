#!/usr/bin/env bash
set -euo pipefail
[[ $EUID -eq 0 ]] || { echo 'Run with sudo' >&2; exit 1; }
project_root=$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)
[[ "$project_root" =~ ^/[a-zA-Z0-9_./-]+$ ]] || { echo 'Use a simple absolute repository path' >&2; exit 1; }
command -v docker >/dev/null
command -v python3 >/dev/null
command -v curl >/dev/null
cat > /etc/systemd/system/company-brain-cert-renew.service <<EOF
[Unit]
Description=Renew Company Brain IP certificate and reload Nginx
Requires=docker.service
After=docker.service network-online.target
Wants=network-online.target

[Service]
Type=oneshot
WorkingDirectory=$project_root
ExecStart=/bin/bash $project_root/scripts/https.sh renew
TimeoutStartSec=30min
EOF
cat > /etc/systemd/system/company-brain-cert-renew.timer <<'EOF'
[Unit]
Description=Check IP certificate renewal every six hours

[Timer]
OnCalendar=*-*-* 00,06,12,18:00:00
RandomizedDelaySec=15min
Persistent=true

[Install]
WantedBy=timers.target
EOF
systemctl daemon-reload
systemctl enable --now company-brain-cert-renew.timer
systemctl list-timers company-brain-cert-renew.timer
