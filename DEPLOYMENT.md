# Stock Finder — Deployment & Infrastructure

## Current: shared Lightsail server (since Nov 2026)

The EC2 instance below no longer exists (instance, Elastic IP and schedules
are gone). Stock Finder now runs in Docker on the **lease-manager-prod**
Lightsail instance, next to the property app.

| Field | Value |
|---|---|
| Instance | `lease-manager-prod`, Lightsail `small_3_0` (2 vCPU, 2 GB RAM), us-east-1, Ubuntu 24.04 |
| IP | `100.59.178.174` (static) |
| SSH | `ssh -i ~/.ssh/laxmi-personal ubuntu@100.59.178.174` |
| URL | `https://stocks.propzeniq.com` (needs the DNS record and Caddy block below) |
| Code | `~/stockfinder` on the server; secrets in `~/stockfinder/deploy/lightsail/.env` |
| Database | SQLite in the Docker volume `stockfinder_data` (`/data/stockfinder.db`) |
| Memory cap | 700 MB (`mem_limit`), so lease-manager always keeps its share |
| Runs | 24/7 (no start/stop schedule); AutoPilot paper autostart is on |

**Deploy** (from the laptop, outside 09:15–16:10 ET when possible):

```bash
scripts/deploy-lightsail.sh              # tests, UI build, ship, restart, wait for healthy
scripts/deploy-lightsail.sh --push-env   # also replaces the server .env with your local one (MYSQL_URL dropped)
```

**How it's wired:** the container joins lease-manager's Docker network
(`lease-manager_default`), and lease-manager's Caddy (which owns ports
80/443 and HTTPS) proxies `stocks.propzeniq.com` to `stockfinder:8000`.
Nothing of lease-manager is changed except one Caddyfile block:

```caddy
# Stock Finder (separate app in ~/stockfinder on this server)
stocks.{$DOMAIN} {
	header {
		Strict-Transport-Security "max-age=31536000"
		X-Content-Type-Options nosniff
		X-Frame-Options DENY
		-Server
	}
	reverse_proxy stockfinder:8000 {
		flush_interval -1   # live updates (server-sent events)
	}
}
```

That Caddyfile is deployed from the lease-manager repo
(`internal-tools/lease-manager/deploy/Caddyfile`), so the block must be
committed there too, or the next lease-manager deploy removes it.

**Analytics data and nightly backup** (see `api/analytics.py`)

- Recorded during the day in the same SQLite database: `scan_round` (every
  Daily Picks scan), `position_mark` (open positions, once a minute).
- 20 minutes after each close the app fills `pick_outcome` (what every
  entered or skipped setup did next, from Tradier 1-minute bars) and
  `daily_summary`, then uploads a gzip copy of the database to
  `s3://stockfinder-backups-664418979724/stockfinder/daily/<date>.db.gz`.
- The bucket is private, encrypted and versioned (overwritten copies kept 30
  days). The server's IAM user `stockfinder-backup` may only upload there.
  Its key is installed with `scripts/install-backup-key.sh` (rotate: run it
  again, then delete the old key in IAM); `--push-env` keeps it.
- On the laptop: `scripts/pull-backup.sh [date]` → `backups/stockfinder-<date>.db`.
- Rerun a day by hand (about 20 days back):
  `docker exec stockfinder-stockfinder-1 python -m api.analytics run-daily 2026-11-12`

**Useful commands on the server**

```bash
cd ~/stockfinder/deploy/lightsail
docker compose logs -f --tail 100        # app logs
docker compose restart                   # restart Stock Finder only
docker stats --no-stream; free -m        # memory check
```

**Rollback:** snapshot `lease-manager-prod-before-stockfinder-2026-11-11`
was taken before the install. To remove Stock Finder only:
`cd ~/stockfinder/deploy/lightsail && docker compose down` (add `-v` to
also delete its database), then remove the Caddy block.

## Old: AWS EC2 instance (deleted)

| Field | Value |
|---|---|
| Instance ID | `i-07a6434db14d346ac` |
| Region | `us-east-1` (us-east-1d) |
| Type | `t3.small` (2 vCPU, 2 GB RAM) |
| OS | Amazon Linux 2023 |
| Elastic IP | `34.202.172.8` (permanent) |
| Elastic IP Allocation | `eipalloc-0c7cbd4ebd5d23489` |
| SSH Key | `~/.ssh/stockfinder-key.pem` |
| App URL | http://34.202.172.8/ |

## Volumes

| Device | Size | Mount | Purpose |
|---|---|---|---|
| `/dev/xvda` | 20 GB gp3 | `/` | OS + app code |
| `/dev/xvdb` | 20 GB gp3 | `/data` | MariaDB data (DeleteOnTermination: false) |

## Auto Start / Stop Schedule

Managed by **AWS EventBridge Scheduler** — no Lambda required.

| Schedule | Time | Cron | Timezone |
|---|---|---|---|
| `stockfinder-start` | 6:00 AM | `cron(0 6 * * ? *)` | America/Los_Angeles |
| `stockfinder-stop` | 6:00 PM | `cron(0 18 * * ? *)` | America/Los_Angeles |

Runs **every day** (7 days/week). Timezone auto-adjusts for PST/PDT.

```bash
# Disable schedules (e.g. vacation)
aws scheduler update-schedule --name stockfinder-start --region us-east-1 --state DISABLED \
  --schedule-expression "cron(0 6 * * ? *)" --schedule-expression-timezone "America/New_York" \
  --target "$(aws scheduler get-schedule --name stockfinder-start --region us-east-1 --query Target --output json)" \
  --flexible-time-window '{"Mode":"OFF"}'

# Re-enable
# (same command with --state ENABLED)

# Delete permanently
aws scheduler delete-schedule --name stockfinder-start --region us-east-1
aws scheduler delete-schedule --name stockfinder-stop  --region us-east-1

# Start / stop manually
aws ec2 start-instances --instance-ids i-07a6434db14d346ac --region us-east-1
aws ec2 stop-instances  --instance-ids i-07a6434db14d346ac --region us-east-1
```

## AutoPilot Paper Trading (Daily Picks)

AutoPilot runs inside the API process, so it trades only while the server and
the app are up. On the Lightsail server it runs 24/7.

**Keys in the server `.env`** (Lightsail: `~/stockfinder/deploy/lightsail/.env`)

| Variable | Needed for |
|---|---|
| `TRADIER_API_KEY` | Live quotes, market-wide discovery, exchange calendar |
| `ALPACA_API_KEY`, `ALPACA_API_SECRET` | Market-wide screener (movers, most-actives) |
| `FINNHUB_API_KEY` | Headlines |
| `ANTHROPIC_API_KEY` | AI research notes on Daily Picks (optional) |
| `SEC_USER_AGENT` | SEC filings, e.g. `"stock-finder you@example.com"` (optional) |

**Daily auto-start (no one needs to press Start)**

```bash
AUTOPILOT_AUTOSTART=true        # off unless set
AUTOPILOT_AUTOSTART_TIME=09:15  # ET; default 09:15
AUTOPILOT_RISK_DOLLARS=50       # $ risked per trade
AUTOPILOT_MAX_PRICE=150
```

On each trading day it starts a Daily Picks **paper** session at 09:15 ET and
stops it with a flatten 10 minutes after the close. Holidays are skipped, and
on early-close days it flattens 5 minutes before the early close. It never
starts a live session. If you stop the session by hand it stays stopped for
the rest of the day. A session you start by hand is never stopped by the
schedule. To skip a stretch of days, set `AUTOPILOT_AUTOSTART=false` and restart.

**Safeguards (defaults)**

| Variable | Default | Effect |
|---|---|---|
| `AUTOPILOT_MIN_PRICE` | 5 | No entries under this price. Can only be raised above $5, never lowered. |
| `AUTOPILOT_PICKS_ALLOW_SHORTS` | false | Short setups are skipped. |
| `AUTOPILOT_PICKS_MAX_PER_SECTOR` | 2 | Max open/pending positions per sector (0 = no limit). |
| `AUTOPILOT_PICKS_ALLOW_LIVE` | false | Daily Picks can't trade real money. Leave off until the paper report meets the bar. |
| `PICK_RESEARCH_MAX_CALLS` | 200 | Daily cap on AI research notes. |

**Rules for a paper-trading server**

- Run exactly one API worker (`--workers 1`, as the service already does).
  Each worker would run its own AutoPilot.
- Deploy outside 09:15–16:10 ET when possible. A restart mid-session is
  handled (open positions are restored and the schedule restarts the
  session), but it interrupts trading for a minute.
- Check results in the UI: AutoPilot → **Daily Picks Paper Results**
  (or `GET /auto/paper-report`). Keep paper trading until it reports
  100+ trades over 30+ trading days.

## Monthly Cost Estimate

| Resource | Detail | $/month |
|---|---|---|
| EC2 t3.small (12 hrs/day × 31 days) | 372 hrs @ $0.0208/hr | ~$7.74 |
| EBS root 20 GB gp3 | $0.08/GB | $1.60 |
| EBS data 20 GB gp3 | $0.08/GB | $1.60 |
| Elastic IP (stopped 12 hrs/day) | 372 hrs @ $0.005/hr | ~$1.86 |
| **Total** | | **~$12.80/month** |

Always-on (24/7) would be ~$22/month. Elastic IP is free while instance is running.

## Server Layout

```
/opt/stockfinder/
├── .env                  ← secrets (not in git)
├── .venv/                ← Python virtualenv
├── api/                  ← FastAPI backend
│   ├── main.py
│   ├── auth.py
│   ├── autotrader.py
│   ├── database.py
│   └── ...
├── ui/
│   ├── dist/             ← built React app (served by nginx)
│   └── src/
├── scripts/
│   ├── setup-ec2.sh
│   └── deploy.sh
└── ...

/data/
└── (MariaDB data directory — on persistent EBS volume)
```

## Services

| Service | Command |
|---|---|
| API status | `sudo systemctl status stockfinder` |
| API logs | `sudo journalctl -u stockfinder -f` |
| Restart API | `sudo systemctl restart stockfinder` |
| Nginx status | `sudo systemctl status nginx` |
| MariaDB status | `sudo systemctl status mariadb` |

## Database

- **Engine**: MariaDB 10.5 (MySQL-compatible)
- **Database**: `stockfinder`
- **App user**: `stockfinder`
- **Connection string in `.env`**: `MYSQL_URL=mysql+pymysql://stockfinder:<password>@localhost:3306/stockfinder`

```bash
# Connect to DB on server
mysql -u stockfinder -p stockfinder

# Check tables
SHOW TABLES;
```

## Authentication

- **Username**: `laxmiraj.p@gmail.com`
- **Password**: stored as bcrypt hash in `/opt/stockfinder/.env` (`AUTH_PASSWORD_HASH`)
- **Session**: httpOnly JWT cookie, 24-hour expiry
- **Secret**: `AUTH_SECRET` in `.env`

To change the password:
```bash
ssh -i ~/.ssh/stockfinder-key.pem ec2-user@34.202.172.8
/opt/stockfinder/.venv/bin/python3 -c "
import bcrypt
h = bcrypt.hashpw(b'NewPassword!', bcrypt.gensalt(12)).decode()
print(h)
"
# Copy the hash, then:
sudo nano /opt/stockfinder/.env   # update AUTH_PASSWORD_HASH=...
sudo systemctl restart stockfinder
```

## Deploy an Update

```bash
# From your Mac, in the stock-finder directory:

# 1. Sync code (never syncs .env)
rsync -av -e "ssh -i ~/.ssh/stockfinder-key.pem" \
  --exclude='.env' --exclude='ui/node_modules' --exclude='ui/dist' \
  --exclude='__pycache__' --exclude='.git' --exclude='*.db' \
  . ec2-user@34.202.172.8:/home/ec2-user/stockfinder/

# 2. SSH and deploy
ssh -i ~/.ssh/stockfinder-key.pem ec2-user@34.202.172.8
sudo cp -r /home/ec2-user/stockfinder/. /opt/stockfinder/
sudo bash /opt/stockfinder/scripts/deploy.sh
```

## SSH Access

```bash
ssh -i ~/.ssh/stockfinder-key.pem ec2-user@34.202.172.8
```

## Security Group (`stockfinder-sg`)

| Port | Protocol | Source |
|---|---|---|
| 22 | TCP | Your IP only |
| 80 | TCP | 0.0.0.0/0 |
| 443 | TCP | 0.0.0.0/0 |

## IAM Resources Created

| Resource | Name | Purpose |
|---|---|---|
| IAM Role | `stockfinder-scheduler-role` | EventBridge Scheduler → EC2 start/stop |
| Key Pair | `stockfinder-key` | SSH access |
| Security Group | `stockfinder-sg` | Firewall rules |

## iPhone Access

Open Safari → `http://34.202.172.8/` → Share → **Add to Home Screen**

Must use Safari (not Chrome) for Add to Home Screen.
