#!/usr/bin/env bash
# PrepperCache
# Copyright (c) 2026 Aaron Morris / A2ThreeD.
# Install Nginx routes and the PipBoy-Cache Kiwix reader asset.

set -euo pipefail

REPO_ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
ENV_FILE="${PREPPERCACHE_ENV_FILE:-$REPO_ROOT/config/preppercache.env}"

if [[ $EUID -ne 0 ]]; then
  echo "Please run as root: sudo $0"
  exit 1
fi

if [[ ! -f "$ENV_FILE" ]]; then
  echo "Missing config file: $ENV_FILE"
  exit 1
fi

# shellcheck source=./load_env.sh
source "$REPO_ROOT/scripts/load_env.sh"
load_preppercache_env "$ENV_FILE"

install -d -m 0755 "$PREPPERCACHE_WEB_ROOT/kiwix-skin"
install -m 0644 "$REPO_ROOT/web/kiwix-skin/viewer.js" "$PREPPERCACHE_WEB_ROOT/kiwix-skin/viewer.js"

PREPPERCACHE_TLS_DIR="${PREPPERCACHE_TLS_DIR:-/etc/preppercache/tls}"
PREPPERCACHE_TLS_PUBLIC_DIR="${PREPPERCACHE_TLS_PUBLIC_DIR:-/srv/preppercache/tls-public}"
export PREPPERCACHE_ENV_FILE="$ENV_FILE"
# Pass all loaded TLS and host settings to the certificate manager.
for name in ${!PREPPERCACHE_TLS_@} ${!PREPPERCACHE_HOST_@} PREPPERCACHE_HOSTNAME PREPPERCACHE_AP_ADDRESS; do
  if [[ -v "$name" ]]; then export "$name"; fi
done
bash "$REPO_ROOT/scripts/manage_tls.sh" ensure

cat > /etc/nginx/sites-available/preppercache.conf <<EOF
server {
    listen 443 ssl default_server;
    listen [::]:443 ssl default_server;
    ssl_certificate $PREPPERCACHE_TLS_DIR/server.crt;
    ssl_certificate_key $PREPPERCACHE_TLS_DIR/server.key;
    ssl_protocols TLSv1.2 TLSv1.3;
    ssl_session_cache shared:preppercache:2m;
    ssl_session_timeout 1h;
    server_name _;

    add_header X-Content-Type-Options "nosniff" always;
    add_header Referrer-Policy "no-referrer" always;

    root $PREPPERCACHE_WEB_ROOT;
    index index.html;

    location = /trust/authority.crt {
        alias $PREPPERCACHE_TLS_PUBLIC_DIR/authority.crt;
        default_type application/x-x509-ca-cert;
        add_header Content-Disposition 'attachment; filename="pipboy-cache-authority.crt"';
        add_header Cache-Control "no-store";
        add_header X-Content-Type-Options "nosniff" always;
        add_header Referrer-Policy "no-referrer" always;
    }

    location = /trust/authority.json {
        alias $PREPPERCACHE_TLS_PUBLIC_DIR/authority.json;
        default_type application/json;
        add_header Cache-Control "no-store";
        add_header X-Content-Type-Options "nosniff" always;
        add_header Referrer-Policy "no-referrer" always;
    }

    location = / {
        try_files /index.html =404;
    }

    location /admin/ {
        add_header X-Content-Type-Options "nosniff" always;
        add_header Referrer-Policy "no-referrer" always;
        add_header X-Frame-Options DENY always;
        alias $PREPPERCACHE_ADMIN_ROOT/;
        index index.html;
        try_files \$uri \$uri/ /admin/index.html;
    }

    location /maps/ {
        alias $PREPPERCACHE_MAPS_ROOT/;
        index index.html;
        try_files \$uri \$uri/ /maps/index.html;
    }

    location /pmtiles/ {
        alias $PREPPERCACHE_MAP_PMTILES_ROOT/;
        default_type application/octet-stream;
        access_log off;
        # Archives can be replaced at the same URL. Revalidate cached byte ranges.
        expires -1;
    }

    location = /api/content/upload {
        client_max_body_size 0;
        client_body_timeout 120s;
        proxy_request_buffering off;
        proxy_http_version 1.1;
        proxy_send_timeout 120s;
        proxy_read_timeout 180s;
        proxy_set_header Host \$http_host;
        proxy_set_header X-Forwarded-Proto \$scheme;
        proxy_pass http://127.0.0.1:$ADMIN_PORT;
    }

    location /api/ {
        proxy_pass http://127.0.0.1:$ADMIN_PORT/api/;
        proxy_http_version 1.1;
        proxy_set_header Host \$http_host;
        proxy_set_header X-Real-IP \$remote_addr;
        proxy_set_header X-Forwarded-For \$proxy_add_x_forwarded_for;
        proxy_set_header X-Forwarded-Proto \$scheme;
    }

    location = /kiwix {
        return 302 /kiwix/;
    }

    location ^~ /kiwix/ {
        proxy_set_header Accept-Encoding "";
        sub_filter '</head>' '<link rel="stylesheet" href="/theme.css"><link rel="stylesheet" href="/kiwix-skin/pipboy-kiwix.css"><script src="/theme.js"></script></head>';
        sub_filter_once on;
        proxy_pass http://127.0.0.1:$KIWIX_PORT/;
        proxy_http_version 1.1;
        proxy_set_header Host \$host;
        proxy_set_header X-Real-IP \$remote_addr;
        proxy_set_header X-Forwarded-For \$proxy_add_x_forwarded_for;
        proxy_set_header X-Forwarded-Proto \$scheme;
        proxy_redirect ~^http://[^/]+:$KIWIX_PORT/(.*)$ /kiwix/\$1;
    }

    location ^~ /skin/ {
        proxy_pass http://127.0.0.1:$KIWIX_PORT/skin/;
        proxy_http_version 1.1;
        proxy_set_header Host \$host;
        proxy_set_header X-Real-IP \$remote_addr;
        proxy_set_header X-Forwarded-For \$proxy_add_x_forwarded_for;
        proxy_set_header X-Forwarded-Proto \$scheme;
    }

    location = /skin/viewer.js {
        alias $PREPPERCACHE_WEB_ROOT/kiwix-skin/viewer.js;
        default_type application/javascript;
        expires 5m;
        add_header Cache-Control "public";
        add_header X-Content-Type-Options "nosniff" always;
        add_header Referrer-Policy "no-referrer" always;
    }

    location ^~ /catalog/ {
        proxy_pass http://127.0.0.1:$KIWIX_PORT/catalog/;
        proxy_http_version 1.1;
        proxy_set_header Host \$host;
        proxy_set_header X-Real-IP \$remote_addr;
        proxy_set_header X-Forwarded-For \$proxy_add_x_forwarded_for;
        proxy_set_header X-Forwarded-Proto \$scheme;
    }

    location = /search {
        proxy_set_header Accept-Encoding "";
        sub_filter '</head>' '<link rel="stylesheet" href="/theme.css"><link rel="stylesheet" href="/kiwix-skin/pipboy-kiwix.css"><script src="/theme.js"></script></head>';
        sub_filter_once on;
        proxy_pass http://127.0.0.1:$KIWIX_PORT/search;
        proxy_http_version 1.1;
        proxy_set_header Host \$host;
        proxy_set_header X-Real-IP \$remote_addr;
        proxy_set_header X-Forwarded-For \$proxy_add_x_forwarded_for;
        proxy_set_header X-Forwarded-Proto \$scheme;
    }

    location = /suggest {
        proxy_pass http://127.0.0.1:$KIWIX_PORT/suggest;
        proxy_http_version 1.1;
        proxy_set_header Host \$host;
        proxy_set_header X-Real-IP \$remote_addr;
        proxy_set_header X-Forwarded-For \$proxy_add_x_forwarded_for;
        proxy_set_header X-Forwarded-Proto \$scheme;
    }

    location = /random {
        proxy_pass http://127.0.0.1:$KIWIX_PORT/random;
        proxy_http_version 1.1;
        proxy_set_header Host \$host;
        proxy_set_header X-Real-IP \$remote_addr;
        proxy_set_header X-Forwarded-For \$proxy_add_x_forwarded_for;
        proxy_set_header X-Forwarded-Proto \$scheme;
    }

    location = /viewer_settings.js {
        proxy_pass http://127.0.0.1:$KIWIX_PORT/viewer_settings.js;
        proxy_http_version 1.1;
        proxy_set_header Host \$host;
        proxy_set_header X-Real-IP \$remote_addr;
        proxy_set_header X-Forwarded-For \$proxy_add_x_forwarded_for;
        proxy_set_header X-Forwarded-Proto \$scheme;
    }

    location ^~ /viewer {
        proxy_set_header Accept-Encoding "";
        sub_filter '</head>' '<link rel="stylesheet" href="/theme.css"><link rel="stylesheet" href="/kiwix-skin/pipboy-kiwix.css"><script src="/theme.js"></script></head>';
        sub_filter_once on;
        proxy_pass http://127.0.0.1:$KIWIX_PORT/viewer;
        proxy_http_version 1.1;
        proxy_set_header Host \$host;
        proxy_set_header X-Real-IP \$remote_addr;
        proxy_set_header X-Forwarded-For \$proxy_add_x_forwarded_for;
        proxy_set_header X-Forwarded-Proto \$scheme;
    }

    location ^~ /content/ {
        proxy_pass http://127.0.0.1:$KIWIX_PORT/content/;
        proxy_http_version 1.1;
        proxy_set_header Host \$host;
        proxy_set_header X-Real-IP \$remote_addr;
        proxy_set_header X-Forwarded-For \$proxy_add_x_forwarded_for;
        proxy_set_header X-Forwarded-Proto \$scheme;
    }

    location ^~ /raw/ {
        proxy_pass http://127.0.0.1:$KIWIX_PORT/raw/;
        proxy_http_version 1.1;
        proxy_set_header Host \$host;
        proxy_set_header X-Real-IP \$remote_addr;
        proxy_set_header X-Forwarded-For \$proxy_add_x_forwarded_for;
        proxy_set_header X-Forwarded-Proto \$scheme;
    }

    location ^~ /catch/ {
        proxy_pass http://127.0.0.1:$KIWIX_PORT/catch/;
        proxy_http_version 1.1;
        proxy_set_header Host \$host;
        proxy_set_header X-Real-IP \$remote_addr;
        proxy_set_header X-Forwarded-For \$proxy_add_x_forwarded_for;
        proxy_set_header X-Forwarded-Proto \$scheme;
    }

    location = /nojs {
        proxy_pass http://127.0.0.1:$KIWIX_PORT/nojs;
        proxy_http_version 1.1;
        proxy_set_header Host \$host;
        proxy_set_header X-Real-IP \$remote_addr;
        proxy_set_header X-Forwarded-For \$proxy_add_x_forwarded_for;
        proxy_set_header X-Forwarded-Proto \$scheme;
    }

    location / {
        try_files \$uri \$uri/ /index.html;
    }
}

server {
    listen 80 default_server;
    listen [::]:80 default_server;
    server_name _;
    add_header X-Content-Type-Options "nosniff" always;
    add_header Referrer-Policy "no-referrer" always;
    root $PREPPERCACHE_WEB_ROOT;

    location = /trust/authority.crt {
        alias $PREPPERCACHE_TLS_PUBLIC_DIR/authority.crt;
        default_type application/x-x509-ca-cert;
        add_header Content-Disposition 'attachment; filename="pipboy-cache-authority.crt"';
        add_header Cache-Control "no-store";
        add_header X-Content-Type-Options "nosniff" always;
        add_header Referrer-Policy "no-referrer" always;
    }

    location = /trust/authority.json {
        alias $PREPPERCACHE_TLS_PUBLIC_DIR/authority.json;
        default_type application/json;
        add_header Cache-Control "no-store";
        add_header X-Content-Type-Options "nosniff" always;
        add_header Referrer-Policy "no-referrer" always;
    }

    location /trust/ {
        index index.html;
    }

    location = /theme.css {
        try_files /theme.css =404;
    }

    location = /theme.js {
        try_files /theme.js =404;
    }

    location / {
        return 301 https://\$host\$request_uri;
    }
}
EOF

cat > /etc/systemd/system/preppercache-tls-renew.service <<EOF
[Unit]
Description=PipBoy-Cache HTTPS certificate renewal
After=network.target

[Service]
Type=oneshot
Environment="PREPPERCACHE_ENV_FILE=$ENV_FILE"
ExecStart=/usr/bin/env bash "$REPO_ROOT/scripts/manage_tls.sh" ensure --reload
EOF

cat > /etc/systemd/system/preppercache-tls-renew.timer <<EOF
[Unit]
Description=Daily PipBoy-Cache HTTPS certificate check

[Timer]
OnCalendar=daily
OnBootSec=2min
Persistent=true

[Install]
WantedBy=timers.target
EOF

systemctl daemon-reload
systemctl enable --now preppercache-tls-renew.timer

rm -f /etc/nginx/sites-enabled/default
ln -sf /etc/nginx/sites-available/preppercache.conf /etc/nginx/sites-enabled/preppercache.conf

nginx -t
systemctl enable nginx
systemctl reload nginx

echo "Nginx site installed and reloaded."
