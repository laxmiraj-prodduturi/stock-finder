#!/usr/bin/env bash
# Deploys Stock Finder to the shared Lightsail server (next to lease-manager),
# from your laptop:
#
#   scripts/deploy-lightsail.sh               # tests, builds UI, deploys, waits for health
#   scripts/deploy-lightsail.sh --skip-tests
#   scripts/deploy-lightsail.sh --push-env    # also copies your local .env to the server
#
# Ships the app files as they are on disk plus the freshly built ui/dist;
# DEPLOYED_COMMIT on the server says "+dirty" if there were uncommitted edits.
# Server secrets live in ~/stockfinder/deploy/lightsail/.env on the server.
# Deploy outside 09:15-16:10 ET when you can: a restart pauses the app's jobs.
set -euo pipefail

HOST=ubuntu@100.59.178.174
KEY=~/.ssh/laxmi-personal
SSH=(ssh -i "$KEY" -o ConnectTimeout=10 "$HOST")
REMOTE=stockfinder
COMPOSE_DIR="$REMOTE/deploy/lightsail"

skip_tests=false
push_env=false
for arg in "$@"; do
  case "$arg" in
    --skip-tests) skip_tests=true ;;
    --push-env) push_env=true ;;
    *) echo "Usage: $0 [--skip-tests] [--push-env]" >&2; exit 2 ;;
  esac
done

say() { printf '\n\033[1m==> %s\033[0m\n' "$*"; }
fail() { printf '\n\033[31mStopped: %s\033[0m\n' "$*" >&2; exit 1; }

cd "$(git rev-parse --show-toplevel)"
commit=$(git rev-parse --short HEAD)
[[ -z "$(git status --porcelain -- api research/*.py src ui/src pyproject.toml Dockerfile deploy)" ]] || commit="$commit+dirty"
echo "Deploying $commit: $(git log -1 --format=%s)"

if [[ "$skip_tests" == false ]]; then
  say "Running tests"
  out=$(.venv/bin/python -m pytest -q 2>&1) || { echo "$out" | tail -25; fail "tests failed"; }
  echo "$out" | grep -E "[0-9]+ passed" | tail -1
fi

say "Building the UI"
(cd ui && npm run build >/dev/null 2>&1) || fail "UI build failed (run 'npm run build' in ui/ to see why)"

say "Copying code to the server"
"${SSH[@]}" "mkdir -p ~/$REMOTE && find ~/$REMOTE -mindepth 1 -maxdepth 1 ! -name deploy -exec rm -rf {} +"
COPYFILE_DISABLE=1 tar --no-xattrs --exclude=__pycache__ --exclude='*.db' --exclude=.env --exclude=.cache --exclude=reports -cf - \
  pyproject.toml README.md Dockerfile .dockerignore src api research deploy ui/dist \
  | "${SSH[@]}" "tar -x -C ~/$REMOTE"
"${SSH[@]}" "echo $commit > ~/$REMOTE/DEPLOYED_COMMIT"

if [[ "$push_env" == true ]]; then
  say "Copying .env (MYSQL_URL dropped; the server uses its own SQLite)"
  # Single-quoted values: Docker Compose would otherwise expand every "$" in
  # them (bcrypt hashes are full of "$") and silently break the login.
  # The S3 backup key lives only on the server (scripts/install-backup-key.sh):
  # keep those lines from the old server .env.
  .venv/bin/python - <<'PY' | "${SSH[@]}" "umask 077 && cd ~/$COMPOSE_DIR \
      && { grep -E '^(BACKUP_S3_BUCKET|BACKUP_S3_PREFIX|AWS_ACCESS_KEY_ID|AWS_SECRET_ACCESS_KEY|AWS_REGION)=' .env 2>/dev/null || true; } > .env.keep \
      && cat > .env.new && cat .env.keep >> .env.new && mv .env.new .env && rm -f .env.keep"
import sys
from dotenv import dotenv_values
for key, value in dotenv_values(".env").items():
    if key == "MYSQL_URL" or value is None:
        continue
    if "'" in value:
        sys.exit(f"{key} contains a single quote; can't copy it safely")
    print(f"{key}='{value}'")
PY
fi
"${SSH[@]}" "test -s ~/$COMPOSE_DIR/.env" || fail "no .env on the server yet; rerun with --push-env"

say "Rebuilding and restarting"
"${SSH[@]}" "cd ~/$COMPOSE_DIR && docker compose up -d --build 2>&1 | tail -3 && docker image prune -f >/dev/null"

say "Waiting for the app to report healthy"
for _ in $(seq 1 40); do
  state=$("${SSH[@]}" "docker inspect -f '{{.State.Health.Status}}' stockfinder-stockfinder-1" 2>/dev/null || true)
  if [[ "$state" == "healthy" ]]; then
    printf '\n\033[32mDone: %s is running.\033[0m\n' "$commit"
    "${SSH[@]}" "docker stats --no-stream --format '{{.Name}}  {{.MemUsage}}'; free -m | sed -n 1,2p"
    exit 0
  fi
  sleep 3
done
fail "not healthy after 2 minutes. On the server: cd ~/$COMPOSE_DIR && docker compose logs --tail 50"
