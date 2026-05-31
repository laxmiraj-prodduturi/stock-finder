#!/usr/bin/env bash
# setup-ec2.sh — Provision a fresh Amazon Linux 2023 EC2 instance for stock-finder.
#
# Run once as ec2-user (or root) immediately after launch:
#   chmod +x setup-ec2.sh && sudo bash setup-ec2.sh
#
# What it does:
#   - Installs Python 3.11, Node 20, Nginx, MySQL 8
#   - Creates the app user, directory layout, and EBS data mount
#   - Creates the MySQL database and app user
#   - Writes the systemd service and nginx config
#   - Opens ports 80 and 443 via firewalld
#
# Prerequisites:
#   - Amazon Linux 2023 (arm64 or x86_64)
#   - An EBS volume attached at /dev/xvdb (20 GB recommended) for persistent DB storage
#   - After this script: copy your repo to /opt/stockfinder and run deploy.sh

set -euo pipefail

# ── Config — edit before running ──────────────────────────────────────────────
APP_USER="stockfinder"
APP_DIR="/opt/stockfinder"
DATA_DIR="/data"                   # EBS mount point for MySQL data dir
DB_NAME="stockfinder"
DB_USER="stockfinder"
DB_PASS="${MYSQL_APP_PASSWORD:-CHANGE_ME_NOW}"   # override via env or edit here
EBS_DEVICE="/dev/xvdb"            # adjust if your EBS device name differs
PYTHON_BIN="python3.11"
NODE_VERSION="20"
# ─────────────────────────────────────────────────────────────────────────────

echo "==> [1/9] System update and base packages"
dnf update -y
dnf install -y \
    python3.11 python3.11-pip python3.11-devel \
    gcc gcc-c++ make \
    nginx \
    git \
    firewalld \
    cronie \
    curl \
    openssl

# ── Node.js (for building the React UI) ──────────────────────────────────────
echo "==> [2/9] Install Node.js ${NODE_VERSION}"
curl -fsSL https://rpm.nodesource.com/setup_${NODE_VERSION}.x | bash -
dnf install -y nodejs

# ── MySQL 8 ──────────────────────────────────────────────────────────────────
echo "==> [3/9] Install MySQL 8"
dnf install -y mysql-server
systemctl enable mysqld
systemctl start mysqld

# Wait for MySQL to be ready
echo "    Waiting for MySQL to start..."
for i in $(seq 1 30); do
    mysqladmin ping --silent 2>/dev/null && break || sleep 2
done

# Secure MySQL and create DB + app user
echo "==> [4/9] Create database and app user"
mysql --user=root <<SQL
ALTER USER 'root'@'localhost' IDENTIFIED BY '${DB_PASS}_root';
DELETE FROM mysql.user WHERE User='';
DELETE FROM mysql.user WHERE User='root' AND Host NOT IN ('localhost', '127.0.0.1', '::1');
DROP DATABASE IF EXISTS test;
DELETE FROM mysql.db WHERE Db='test' OR Db='test\\_%';
FLUSH PRIVILEGES;

CREATE DATABASE IF NOT EXISTS ${DB_NAME}
    CHARACTER SET utf8mb4
    COLLATE utf8mb4_unicode_ci;

CREATE USER IF NOT EXISTS '${DB_USER}'@'localhost'
    IDENTIFIED BY '${DB_PASS}';

GRANT ALL PRIVILEGES ON ${DB_NAME}.* TO '${DB_USER}'@'localhost';
FLUSH PRIVILEGES;
SQL
echo "    MySQL ready. DB='${DB_NAME}' user='${DB_USER}'"

# ── EBS data volume ───────────────────────────────────────────────────────────
echo "==> [5/9] Mount EBS data volume (${EBS_DEVICE} -> ${DATA_DIR})"
if [ -b "${EBS_DEVICE}" ]; then
    if ! blkid "${EBS_DEVICE}" | grep -q ext4; then
        mkfs -t ext4 "${EBS_DEVICE}"
    fi
    mkdir -p "${DATA_DIR}"
    mount "${EBS_DEVICE}" "${DATA_DIR}" 2>/dev/null || true
    # Persist mount across reboots
    FSTAB_ENTRY="${EBS_DEVICE}  ${DATA_DIR}  ext4  defaults,nofail  0  2"
    grep -qF "${EBS_DEVICE}" /etc/fstab || echo "${FSTAB_ENTRY}" >> /etc/fstab
    echo "    EBS mounted at ${DATA_DIR}"
else
    echo "    WARNING: ${EBS_DEVICE} not found — skipping EBS mount. SQLite will be used."
fi

# ── App user and directories ──────────────────────────────────────────────────
echo "==> [6/9] Create app user '${APP_USER}' and directories"
id "${APP_USER}" &>/dev/null || useradd --system --shell /sbin/nologin --home "${APP_DIR}" "${APP_USER}"
mkdir -p "${APP_DIR}" "${DATA_DIR}/stockfinder"
chown -R "${APP_USER}:${APP_USER}" "${APP_DIR}" "${DATA_DIR}/stockfinder"

# ── Python virtual environment ────────────────────────────────────────────────
echo "==> [7/9] Create Python virtualenv at ${APP_DIR}/.venv"
${PYTHON_BIN} -m venv "${APP_DIR}/.venv"
chown -R "${APP_USER}:${APP_USER}" "${APP_DIR}/.venv"

# ── Systemd service ───────────────────────────────────────────────────────────
echo "==> [8/9] Write systemd service"
cat > /etc/systemd/system/stockfinder.service <<UNIT
[Unit]
Description=Stock Finder API (FastAPI + uvicorn)
After=network.target mysqld.service
Requires=mysqld.service

[Service]
Type=simple
User=${APP_USER}
Group=${APP_USER}
WorkingDirectory=${APP_DIR}/api
EnvironmentFile=${APP_DIR}/.env
ExecStart=${APP_DIR}/.venv/bin/uvicorn main:app --host 127.0.0.1 --port 8000 --workers 1
Restart=on-failure
RestartSec=10
StandardOutput=journal
StandardError=journal
SyslogIdentifier=stockfinder
# SSE connections can be long-lived; give generous timeout
TimeoutStopSec=30

[Install]
WantedBy=multi-user.target
UNIT

systemctl daemon-reload
systemctl enable stockfinder

# ── Nginx ─────────────────────────────────────────────────────────────────────
echo "==> [9/9] Configure nginx"
cat > /etc/nginx/conf.d/stockfinder.conf <<'NGINX'
server {
    listen 80;
    server_name _;

    # React static build
    root /opt/stockfinder/ui/dist;
    index index.html;

    # API proxy — all /api/* -> FastAPI
    location /api/ {
        rewrite ^/api/(.*)$ /$1 break;
        proxy_pass         http://127.0.0.1:8000;
        proxy_http_version 1.1;
        proxy_set_header   Host $host;
        proxy_set_header   X-Real-IP $remote_addr;
        proxy_set_header   X-Forwarded-For $proxy_add_x_forwarded_for;

        # SSE — disable buffering so events stream in real time
        proxy_set_header   Connection '';
        proxy_buffering    off;
        proxy_cache        off;
        proxy_read_timeout 3600s;
        chunked_transfer_encoding on;
    }

    # React Router — return index.html for all non-file routes
    location / {
        try_files $uri $uri/ /index.html;
    }

    # Security headers
    add_header X-Frame-Options "SAMEORIGIN";
    add_header X-Content-Type-Options "nosniff";
}
NGINX

# Validate and reload nginx
nginx -t
systemctl enable nginx
systemctl reload nginx || systemctl start nginx

# ── Firewall ──────────────────────────────────────────────────────────────────
systemctl enable firewalld
systemctl start firewalld
firewall-cmd --permanent --add-service=http
firewall-cmd --permanent --add-service=https
firewall-cmd --permanent --add-service=ssh
firewall-cmd --reload

# ── Done ─────────────────────────────────────────────────────────────────────
echo ""
echo "============================================================"
echo " EC2 setup complete!"
echo "============================================================"
echo ""
echo " Next steps:"
echo "   1. Upload your repo:  rsync -av --exclude='.env' --exclude='ui/node_modules' \\"
echo "                           . ec2-user@<IP>:/opt/stockfinder/"
echo "   2. Create the .env:   nano /opt/stockfinder/.env"
echo "      Required vars:"
echo "        ANTHROPIC_API_KEY=..."
echo "        TRADIER_API_KEY=..."
echo "        TRADIER_TRADING_BASE_URL=https://api.tradier.com"
echo "        MYSQL_URL=mysql+pymysql://${DB_USER}:${DB_PASS}@localhost:3306/${DB_NAME}"
echo "        AUTO_PROFIT_TARGET=0.50"
echo "        AUTO_STOP_LOSS=0.25"
echo "        RISK_MAX_SPREAD=0.05"
echo "   3. Run deploy:        sudo bash /opt/stockfinder/scripts/deploy.sh"
echo ""
echo " MySQL root password:  ${DB_PASS}_root"
echo " MySQL app password:   ${DB_PASS}"
echo " Save these somewhere safe!"
echo ""
