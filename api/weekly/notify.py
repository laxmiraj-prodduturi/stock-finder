"""
Email for Weekly Picks, through Gmail SMTP with an app password (or any SMTP server).

  trading server   picks arrived (local vs Claude vs numbers), Friday results, and an alert when
                   the research machine hasn't reported by Monday WEEKLY_EXPECT_BY (default 08:00 ET)
  research machine its own run or its push to the trading server failed

Settings (env): NOTIFY_EMAIL_TO, NOTIFY_SMTP_USER (the Gmail address), NOTIFY_SMTP_PASSWORD (a Google
app password), NOTIFY_SMTP_HOST (default smtp.gmail.com), NOTIFY_SMTP_PORT (default 587).
Without them nothing is sent. Sending never raises; failures are logged.
"""
from __future__ import annotations

import logging
import os
import smtplib
import socket
from email.message import EmailMessage
from typing import List, Optional

logger = logging.getLogger(__name__)

APP_URL = "https://stocks.propzeniq.com"


def configured() -> bool:
    return all(os.environ.get(k, "").strip() for k in ("NOTIFY_EMAIL_TO", "NOTIFY_SMTP_USER", "NOTIFY_SMTP_PASSWORD"))


def send(subject: str, body: str) -> bool:
    if not configured():
        logger.info("weekly notify: email not configured, skipped: %s", subject)
        return False
    user = os.environ["NOTIFY_SMTP_USER"].strip()
    msg = EmailMessage()
    msg["Subject"], msg["From"], msg["To"] = subject, f"Stock Finder <{user}>", os.environ["NOTIFY_EMAIL_TO"].strip()
    msg.set_content(body)
    try:
        port = int(os.environ.get("NOTIFY_SMTP_PORT", "") or 587)
        with smtplib.SMTP(os.environ.get("NOTIFY_SMTP_HOST", "") or "smtp.gmail.com", port, timeout=30) as s:
            s.starttls()
            s.ehlo()
            # One attempt with PLAIN: after a rejected login Gmail closes the connection, which would
            # otherwise surface as a vague SMTPServerDisconnected instead of the 535 "not accepted".
            if "plain" in s.esmtp_features.get("auth", "").lower():
                s.esmtp_features["auth"] = "PLAIN"
            s.login(user, os.environ["NOTIFY_SMTP_PASSWORD"].strip().replace(" ", ""))
            s.send_message(msg)
        logger.info("weekly notify: sent '%s'", subject)
        return True
    except smtplib.SMTPAuthenticationError as exc:
        logger.warning("weekly notify: the mail server rejected NOTIFY_SMTP_USER / NOTIFY_SMTP_PASSWORD (%s). For Gmail, "
                       "the app password must be created in that same account.", exc.smtp_code)
        return False
    except Exception as exc:
        logger.warning("weekly notify: sending '%s' failed: %s", subject, type(exc).__name__)
        return False


def send_once(kind: str, key: str, subject: str, body: str) -> bool:
    from api.weekly import store
    if store.notice_sent(kind, key):
        return False
    ok = send(subject, body)
    if ok:
        store.mark_notice(kind, key)
    return ok


# ── formatting ───────────────────────────────────────────────────────────────

NAMES = {"local": "Local model", "claude": "Claude", "numbers": "Numbers only (no AI)"}


def _money(v) -> str:
    return "n/a" if v is None else f"${v:,.2f}"


def _pct(v) -> str:
    return "n/a" if v is None else f"{v:+.2f}%"


def pick_lines(picks: List[dict]) -> List[str]:
    if not picks:
        return ["  (no picks)"]
    return [f"  {p['rank']}. {p['symbol']:<6} buy ≤ {_money(p['entry_limit'])}  stop {_money(p['stop'])}  "
            f"target {_money(p['target'])}  {p.get('why') or ''}"[:220] for p in picks]


def picks_email(run_id: int) -> bool:
    from api.weekly import store
    run = store.get(run_id)
    if not run:
        return False
    lists = {l["source"]: l for l in store.lists_for_run(run_id)}
    m = run.get("market") or {}
    counts = " / ".join(f"{len(lists[s]['picks']) if s in lists and lists[s]['status'] == 'ready' else '–'} {s}"
                        for s in ("local", "claude", "numbers"))
    stand_down = all(lists.get(s, {}).get("status") == "skipped" for s in ("claude", "numbers")) and not run["picks"]
    subject = (f"Weekly Picks, week of {run['week_of']}: no picks (VIX {m.get('vix')})" if stand_down
               else f"Weekly Picks, week of {run['week_of']}: {counts}")
    lines = [f"Week of {run['week_of']}. Research by {run.get('model')} on {run['source'].replace('import:', '')}.",
             f"Market: {m.get('text') or 'n/a'}", ""]
    if m.get("note"):
        lines += [f"Local model's market note: {m['note']}", ""]
    for src in ("local", "claude", "numbers"):
        l = lists.get(src)
        if not l:
            continue
        head = NAMES[src]
        if src == "claude" and l["detail"].get("model"):
            cost = (l["detail"].get("usage") or {}).get("cost_usd")
            head += f" ({l['detail']['model']}, about {_money(cost)})"
        lines.append(head + ":")
        if l["status"] == "ready":
            lines += pick_lines(l["picks"])
        else:
            lines.append(f"  {l['status']}: {l['detail'].get('why') or l.get('error') or ''}")
        lines.append("")
    week = (m.get("week") or {})
    if week.get("first"):
        lines.append(f"Buy orders valid {week['first']} to {week['entry_deadline']}; time exit {week['last']} 15:50 ET. Paper trading only.")
    lines.append(f"Details: {APP_URL} (Weekly Picks tab)")
    return send_once("picks", str(run_id), subject, "\n".join(lines))


def results_email(week_of: str) -> bool:
    from api.weekly import compare, paper
    ov = compare.overview()
    wk = next((w for w in ov["weeks"] if w["week_of"] == week_of), None)
    if not wk:
        return False
    lines = [f"Results for the week of {week_of} (same rules for every list; unfilled picks count as 0%).", ""]
    for src in compare.SOURCES:
        l = wk["lists"].get(src)
        if not l:
            continue
        sc = l.get("score") or {}
        if l["status"] != "ready":
            lines.append(f"{NAMES[src]}: {l['status']}")
            continue
        lines.append(f"{NAMES[src]}: {sc.get('picks', 0)} picks, {sc.get('filled', 0)} filled, {sc.get('wins', 0)} won, "
                     f"return per pick {_pct(sc.get('return_per_pick_pct'))}, avg {sc.get('avg_r') if sc.get('avg_r') is not None else 'n/a'}R")
        for t in sc.get("trades") or []:
            if t["filled"]:
                lines.append(f"    {t['symbol']:<6} {t['reason']:<9} {_pct(t['ret_pct'])}  ({t['r']}R)")
            else:
                lines.append(f"    {t['symbol']:<6} not filled")
    lines += ["", f"SPY that week: {_pct(wk.get('spy_pct'))}", "", "All weeks so far:"]
    for src in compare.SOURCES:
        t = ov["totals"].get(src) or {}
        lines.append(f"  {NAMES[src]}: {t.get('weeks', 0)} weeks, {t.get('trades', 0)} trades, "
                     f"sum of weekly returns {_pct(t.get('sum_return_pct'))}, avg {t.get('avg_r') if t.get('avg_r') is not None else 'n/a'}R")
    if paper.enabled():
        p = paper.summary(limit=1)
        lines += ["", f"Weekly Picks paper account: {_money(p['value'])} ({_pct(p['return_pct'])})"]
    lines.append(f"\n{APP_URL} (Weekly Picks tab)")
    return send_once("results", week_of, f"Weekly Picks results, week of {week_of}", "\n".join(lines))


def missing_email(week_of: str, last_seen: Optional[str]) -> bool:
    body = (f"No research run has arrived for the week of {week_of}.\n\n"
            f"Last run received: {last_seen or 'never'}.\n\n"
            "Check the research Mac: is it on, logged in, awake (lid open) and online? On it, the app log is "
            "~/stockfinder-data/app.log. Once it is back, it runs on its own until Tuesday, or press "
            "'Run research now' at http://<research Mac>:8000.")
    return send_once("missing", week_of, f"Weekly Picks: no research run for the week of {week_of}", body)


def failure_email(what: str, detail: str, key: str) -> bool:
    host = socket.gethostname()
    return send_once("failure", key[:40], f"Weekly Picks: {what} on {host}",
                     f"{what} on {host}.\n\n{detail}\n\nLog: ~/stockfinder-data/app.log")
