#!/usr/bin/env bash
# Downloads a nightly database backup from S3 for analysis on this laptop
# (uses your own AWS CLI login). Run from the repo:
#
#   scripts/pull-backup.sh              # latest
#   scripts/pull-backup.sh 2026-11-12   # one day
#
# Writes backups/stockfinder-<day>.db (git-ignored). Open it with sqlite3,
# pandas (pd.read_sql) or DuckDB; the analytics tables are described in
# api/analytics.py.
set -euo pipefail
BUCKET=stockfinder-backups-664418979724
PREFIX=stockfinder/daily/

cd "$(git rev-parse --show-toplevel)"
day=${1:-}
if [[ -z "$day" ]]; then
  key=$(aws s3api list-objects-v2 --bucket "$BUCKET" --prefix "$PREFIX" \
          --query 'sort_by(Contents, &Key)[-1].Key' --output text)
  [[ "$key" != "None" ]] || { echo "No backups in s3://$BUCKET/$PREFIX yet" >&2; exit 1; }
  day=$(basename "$key" .db.gz)
fi
mkdir -p backups
aws s3 cp --quiet "s3://$BUCKET/$PREFIX$day.db.gz" - | gunzip > "backups/stockfinder-$day.db"
echo "backups/stockfinder-$day.db"
sqlite3 "backups/stockfinder-$day.db" "select trade_date, trades, wins, losses, realized_pnl, total_r, setups_seen, entered, skipped from daily_summary order by trade_date desc limit 5" 2>/dev/null || true
