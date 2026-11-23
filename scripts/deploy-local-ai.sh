#!/usr/bin/env bash
# Sets up / updates the Weekly Picks research machine (a Mac on the home network) from this laptop:
#
#   scripts/deploy-local-ai.sh                  # tests, UI build, copy, install, restart
#   scripts/deploy-local-ai.sh --skip-tests
#   HOST=me@other.local MODEL=qwen3.5:4b scripts/deploy-local-ai.sh
#
# On the research machine it installs, all inside the user's home folder (no sudo):
#   ~/stockfinder          the app (code replaced on every deploy; .env and .venv kept)
#   ~/stockfinder-data     SQLite database and logs (never touched by a deploy)
#   ~/stockfinder-ai       uv (Python manager) and the Ollama binary, if Ollama isn't installed already
#   ~/Library/LaunchAgents com.stockfinder.ollama, .app (127.0.0.1:8001) and .relay (LAN port 8000),
#                          started at login, restarted if they stop
#
# Its .env is generated here: only the market-data keys and the login are copied from your
# .env (no Anthropic key: research uses the local model only), plus the research-machine
# settings below. WEEKLY_IMPORT_TOKEN in your .env is the shared secret with the AWS server
# (created on first use); the AWS server needs the same value.
set -euo pipefail

HOST=${HOST:-laxmirajreddy@personal.local}
KEY=${KEY:-~/.ssh/laxmi-personal}
MODEL=${MODEL:-qwen3.5:4b}
PUSH_URL=${PUSH_URL:-https://stocks.propzeniq.com/weekly/import}
SSH=(ssh -i "$KEY" -o IdentitiesOnly=yes -o ConnectTimeout=10 "$HOST")

skip_tests=false
for arg in "$@"; do
  case "$arg" in
    --skip-tests) skip_tests=true ;;
    *) echo "Usage: $0 [--skip-tests]" >&2; exit 2 ;;
  esac
done

say() { printf '\n\033[1m==> %s\033[0m\n' "$*"; }
fail() { printf '\n\033[31mStopped: %s\033[0m\n' "$*" >&2; exit 1; }

cd "$(git rev-parse --show-toplevel)"
commit=$(git rev-parse --short HEAD)
[[ -z "$(git status --porcelain -- api src ui/src pyproject.toml deploy)" ]] || commit="$commit+dirty"

say "Checking access to $HOST"
"${SSH[@]}" -o BatchMode=yes true 2>/dev/null \
  || fail "can't log in to $HOST with $KEY. Run once: ssh-copy-id -i $KEY.pub $HOST"
arch=$("${SSH[@]}" uname -m)
[[ "$arch" == "arm64" ]] || echo "Note: $HOST is $arch, not Apple Silicon: the model runs on the CPU (slower; a weekly run may take an hour)."
uv_arch=$([[ "$arch" == "arm64" ]] && echo aarch64 || echo x86_64)
skew=$(( $("${SSH[@]}" date +%s) - $(date +%s) ))
(( ${skew#-} < 300 )) || fail "the clock on $HOST is off by $(( ${skew#-} / 86400 )) days, so HTTPS fails there. On that Mac: System Settings → General → Date & Time → Set time automatically, then rerun."

if [[ "$skip_tests" == false ]]; then
  say "Running tests"
  out=$(.venv/bin/python -m pytest -q 2>&1) || { echo "$out" | tail -25; fail "tests failed"; }
  echo "$out" | grep -E "[0-9]+ passed" | tail -1
fi

say "Building the UI"
(cd ui && npm run build >/dev/null 2>&1) || fail "UI build failed (run 'npm run build' in ui/ to see why)"

say "Shared token with the AWS server"
if ! grep -q '^WEEKLY_IMPORT_TOKEN=' .env; then
  printf '\n# Weekly Picks: shared secret between the research machine and the AWS server\nWEEKLY_IMPORT_TOKEN=%s\n' \
    "$(.venv/bin/python -c 'import secrets; print(secrets.token_urlsafe(32))')" >> .env
  echo "Created WEEKLY_IMPORT_TOKEN in .env (the AWS server needs it too)."
else
  echo "Using WEEKLY_IMPORT_TOKEN from .env."
fi

say "Copying code"
"${SSH[@]}" "mkdir -p ~/stockfinder ~/stockfinder-data ~/stockfinder-ai/bin && \
  find ~/stockfinder -mindepth 1 -maxdepth 1 ! -name .venv ! -name .env -exec rm -rf {} +"
COPYFILE_DISABLE=1 tar --no-xattrs --exclude=__pycache__ --exclude='*.db' --exclude=.env -cf - \
  pyproject.toml README.md src api deploy/local-ai ui/dist \
  | "${SSH[@]}" "tar -x -C ~/stockfinder"
"${SSH[@]}" "echo $commit > ~/stockfinder/DEPLOYED_COMMIT"

say "Writing the research machine's .env"
.venv/bin/python - "$MODEL" "$PUSH_URL" <<'PY' | "${SSH[@]}" "umask 077 && sed \"s#__HOME__#\$HOME#g\" > ~/stockfinder/.env"
import sys
from dotenv import dotenv_values
model, push_url = sys.argv[1], sys.argv[2]
src = dotenv_values(".env")
COPY = ["TRADIER_API_KEY", "FINNHUB_API_KEY", "ALPACA_API_KEY", "ALPACA_API_SECRET",
        "AUTH_USERNAME", "AUTH_PASSWORD_HASH", "AUTH_SECRET", "SEC_USER_AGENT",
        "NOTIFY_EMAIL_TO", "NOTIFY_SMTP_USER", "NOTIFY_SMTP_PASSWORD"]   # failure emails
FIXED = {
    "MYSQL_URL": "sqlite:///__HOME__/stockfinder-data/stockfinder.db",
    "UI_DIST": "__HOME__/stockfinder/ui/dist",
    # this machine researches; AWS trades
    "WEEKLY_RESEARCH_ENABLED": "true", "WEEKLY_MODEL": model, "WEEKLY_PAPER": "false",
    "RADAR_ENABLED": "true",   # the always-on research radar (api/radar)
    "WEEKLY_PUSH_URL": push_url, "WEEKLY_PUSH_TOKEN": src.get("WEEKLY_IMPORT_TOKEN") or "",
    # nothing else runs here: no AutoPilot, no Trade Research, no Claude, no backups
    "AUTOPILOT_AUTOSTART": "false", "TRADE_RESEARCH_AUTO": "false", "TRADE_RESEARCH_ENABLED": "false",
    "PICK_RESEARCH_ENABLED": "false", "TOP50_AI_ENABLED": "false", "TOP50_SCHEDULE": "false",
    "TOP50_LABELS_DAILY": "false", "ANALYTICS_DAILY": "false",
}
if not FIXED["WEEKLY_PUSH_TOKEN"]:
    sys.exit("WEEKLY_IMPORT_TOKEN missing from .env")
print("# Generated by scripts/deploy-local-ai.sh; edits are overwritten on the next deploy")
for k in COPY:
    if src.get(k):
        if "'" in src[k]:
            sys.exit(f"{k} contains a single quote; can't copy it safely")
        print(f"{k}='{src[k]}'")
for k, v in FIXED.items():
    print(f"{k}='{v}'")
PY

say "Installing Python and the app's packages"
"${SSH[@]}" 'set -e
  UV=~/stockfinder-ai/bin/uv
  if [ ! -x "$UV" ]; then
    curl -fsSL https://github.com/astral-sh/uv/releases/latest/download/uv-'"$uv_arch"'-apple-darwin.tar.gz \
      | tar -xz -C ~/stockfinder-ai/bin --strip-components=1
  fi
  cd ~/stockfinder
  [ -x .venv/bin/python ] || "$UV" venv --python 3.12 .venv -q
  # --only-binary: newer cryptography releases have no Intel-Mac wheel; take the newest that does
  "$UV" pip install --python .venv/bin/python -q --only-binary cryptography,torch ".[api,radar]"
  .venv/bin/python -c "import fastapi, yfinance; print(\"packages ok\")"'

say "Installing Ollama"
ollama_bin=$("${SSH[@]}" 'for p in "$(command -v ollama 2>/dev/null)" /opt/homebrew/bin/ollama /usr/local/bin/ollama \
    /Applications/Ollama.app/Contents/Resources/ollama ~/stockfinder-ai/ollama/ollama; do
    [ -n "$p" ] && [ -x "$p" ] && { echo "$p"; exit 0; }; done
  mkdir -p ~/stockfinder-ai/ollama
  curl -fsSL https://github.com/ollama/ollama/releases/latest/download/ollama-darwin.tgz | tar -xz -C ~/stockfinder-ai/ollama
  echo ~/stockfinder-ai/ollama/ollama')
echo "Ollama: $ollama_bin ($("${SSH[@]}" "'$ollama_bin' --version 2>/dev/null | tail -1"))"

say "Starting the services"
"${SSH[@]}" "OLLAMA_BIN='$ollama_bin' bash -s" <<'REMOTE' \
  || fail "launchctl failed. The services need someone logged in on that Mac (a login session); log in there and rerun."
set -e
U=$(id -u); LA=~/Library/LaunchAgents; SRC=~/stockfinder/deploy/local-ai
mkdir -p "$LA"; chmod +x "$SRC/run-app.sh"

stop() {   # unload and wait until launchd has really let go (bootstrap right after bootout fails with error 5)
  launchctl bootout "gui/$U/com.stockfinder.$1" 2>/dev/null || true
  for _ in $(seq 1 15); do launchctl print "gui/$U/com.stockfinder.$1" >/dev/null 2>&1 || return 0; sleep 1; done
}
start() {
  for _ in 1 2 3; do launchctl bootstrap "gui/$U" "$LA/com.stockfinder.$1.plist" 2>/dev/null && return 0; sleep 3; done
  launchctl bootstrap "gui/$U" "$LA/com.stockfinder.$1.plist"   # last try shows the error
}

# Ollama: ours, unless the Ollama app is already serving on 11434
if curl -fs -m 3 http://127.0.0.1:11434/api/version >/dev/null && ! launchctl print "gui/$U/com.stockfinder.ollama" >/dev/null 2>&1; then
  echo 'Ollama is already running on this Mac: using it.'
else
  sed -e "s#__HOME__#$HOME#g" -e "s#__OLLAMA__#$OLLAMA_BIN#g" "$SRC/com.stockfinder.ollama.plist" > "$LA/com.stockfinder.ollama.plist"
  stop ollama; start ollama
fi
for svc in app relay; do
  sed "s#__HOME__#$HOME#g" "$SRC/com.stockfinder.$svc.plist" > "$LA/com.stockfinder.$svc.plist"
  stop "$svc"
done
start app
start relay
REMOTE

say "Downloading the model $MODEL (first time: a few GB)"
"${SSH[@]}" "for i in \$(seq 1 20); do curl -fs -m 2 http://127.0.0.1:11434/api/version >/dev/null && break; sleep 1; done
  OLLAMA_HOST=127.0.0.1:11434 '$ollama_bin' pull '$MODEL' 2>&1 | tail -1"

say "Checking"
for _ in $(seq 1 30); do
  if "${SSH[@]}" "curl -fs -m 3 http://127.0.0.1:8001/health >/dev/null && curl -fs -m 3 http://127.0.0.1:8000/health >/dev/null"; then
    lan=$("${SSH[@]}" "ipconfig getifaddr en0 2>/dev/null || ipconfig getifaddr en1 2>/dev/null || echo ${HOST#*@}")
    printf '\n\033[32mDone: %s is running.\033[0m  Open http://%s:8000 (Weekly Picks tab)\n' "$commit" "$lan"
    "${SSH[@]}" "memory_pressure 2>/dev/null | tail -1; '$ollama_bin' list 2>/dev/null | sed -n 1,5p"
    exit 0
  fi
  sleep 2
done
fail "the app did not answer. Log on that Mac: ~/stockfinder-data/app.log"
