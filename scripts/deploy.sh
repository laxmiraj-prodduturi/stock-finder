#!/usr/bin/env bash
# deploy.sh — Deploy / update stock-finder on the same EC2 instance.
#
# Run after setup-ec2.sh, and again for every code update:
#   sudo bash /opt/stockfinder/scripts/deploy.sh
#
# What it does:
#   1. Pulls latest code from git (if REPO_URL is set) OR uses existing files
#   2. Installs / updates Python dependencies into the virtualenv
#   3. Builds the React UI (npm ci + npm run build)
#   4. (Re)starts the FastAPI systemd service
#   5. Confirms the API is healthy

set -euo pipefail

APP_DIR="/opt/stockfinder"
APP_USER="stockfinder"
VENV="${APP_DIR}/.venv"
PYTHON="${VENV}/bin/python"
PIP="${VENV}/bin/pip"
SERVICE="stockfinder"

# Optional: set REPO_URL to pull latest from git on every deploy.
# Leave empty to skip git pull (useful when you rsync files manually).
REPO_URL="${REPO_URL:-}"
REPO_BRANCH="${REPO_BRANCH:-main}"

# ─────────────────────────────────────────────────────────────────────────────
cd "${APP_DIR}"

echo "==> [1/5] Pull latest code"
if [ -n "${REPO_URL}" ]; then
    if [ -d ".git" ]; then
        git fetch origin
        git reset --hard "origin/${REPO_BRANCH}"
        echo "    Updated from ${REPO_URL} (branch: ${REPO_BRANCH})"
    else
        git clone --branch "${REPO_BRANCH}" "${REPO_URL}" /tmp/stockfinder_clone
        rsync -a --exclude='.git' --exclude='.env' /tmp/stockfinder_clone/ "${APP_DIR}/"
        rm -rf /tmp/stockfinder_clone
        echo "    Cloned from ${REPO_URL}"
    fi
else
    echo "    REPO_URL not set — using files already in ${APP_DIR}"
fi

# ── Ensure .env exists ────────────────────────────────────────────────────────
if [ ! -f "${APP_DIR}/.env" ]; then
    echo ""
    echo "ERROR: ${APP_DIR}/.env not found."
    echo "  Copy .env.example and fill in real values before deploying:"
    echo "  cp ${APP_DIR}/.env.example ${APP_DIR}/.env && nano ${APP_DIR}/.env"
    exit 1
fi

echo "==> [2/5] Install / update Python dependencies"
"${PIP}" install --quiet --upgrade pip
# Install base package (src/stock_finder + root requirements)
"${PIP}" install --quiet -e ".[api]" 2>/dev/null || true
# Install any extra API deps not in pyproject.toml
"${PIP}" install --quiet \
    fastapi \
    "uvicorn[standard]" \
    "anthropic>=0.111" \
    python-dotenv \
    "sqlalchemy>=2.0" \
    pymysql \
    "yfinance>=1.0" \
    "pandas>=2.2,<3" \
    "numpy>=1.26,<2" \
    requests \
    python-dateutil \
    tzdata
echo "    Python deps up to date"

echo "==> [3/5] Build React UI"
cd "${APP_DIR}/ui"
# Use npm ci for reproducible builds (respects package-lock.json)
npm ci --silent
npm run build
echo "    UI built at ${APP_DIR}/ui/dist"

cd "${APP_DIR}"

echo "==> [4/5] Fix file ownership"
chown -R "${APP_USER}:${APP_USER}" "${APP_DIR}"

echo "==> [5/5] Restart API service"
systemctl daemon-reload
if systemctl is-active --quiet "${SERVICE}"; then
    systemctl restart "${SERVICE}"
    echo "    Service restarted"
else
    systemctl start "${SERVICE}"
    echo "    Service started"
fi

# ── Health check ──────────────────────────────────────────────────────────────
echo ""
echo "    Waiting for API to become healthy..."
for i in $(seq 1 15); do
    STATUS=$(curl -s -o /dev/null -w "%{http_code}" http://127.0.0.1:8000/health 2>/dev/null || true)
    if [ "${STATUS}" = "200" ]; then
        echo "    Health check PASSED (HTTP 200)"
        break
    fi
    sleep 2
    if [ "${i}" -eq 15 ]; then
        echo "    WARNING: Health check did not return 200 after 30s"
        echo "    Check logs: journalctl -u ${SERVICE} -n 50"
    fi
done

# ── Summary ───────────────────────────────────────────────────────────────────
INSTANCE_IP=$(curl -s --max-time 3 http://169.254.169.254/latest/meta-data/public-ipv4 2>/dev/null || echo "<your-ec2-ip>")
echo ""
echo "============================================================"
echo " Deploy complete!"
echo "============================================================"
echo ""
echo " App URL:      http://${INSTANCE_IP}/"
echo " API health:   http://${INSTANCE_IP}/api/health"
echo " Logs:         journalctl -u ${SERVICE} -f"
echo " Service:      systemctl status ${SERVICE}"
echo ""
