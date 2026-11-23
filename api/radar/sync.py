"""
Research machine ↔ trading server, with the same shared token as Weekly Picks
(WEEKLY_PUSH_TOKEN here = WEEKLY_IMPORT_TOKEN there).

  fetch_holdings()  GET  <server>/radar/universe   open and pending paper positions
  push()            POST <server>/radar/import     notes not sent yet, with their headlines

<server> = RADAR_SERVER_URL, else the scheme and host of WEEKLY_PUSH_URL.
"""
from __future__ import annotations

import logging
import os
import socket
from typing import List, Optional
from urllib.parse import urlsplit

import requests

from api.radar import store

logger = logging.getLogger(__name__)


def server() -> Optional[str]:
    url = os.environ.get("RADAR_SERVER_URL", "").strip()
    if url:
        return url.rstrip("/")
    push = os.environ.get("WEEKLY_PUSH_URL", "").strip()
    if not push:
        return None
    p = urlsplit(push)
    return f"{p.scheme}://{p.netloc}"


def _headers() -> dict:
    return {"X-Weekly-Token": os.environ.get("WEEKLY_PUSH_TOKEN", "").strip()}


def fetch_holdings() -> List[dict]:
    base = server()
    if not base or not _headers()["X-Weekly-Token"]:
        return []
    r = requests.get(f"{base}/radar/universe", headers=_headers(), timeout=20)
    r.raise_for_status()
    return [h for h in r.json().get("holdings", []) if isinstance(h, dict) and h.get("symbol")]


def push(limit: int = 50) -> dict:
    base = server()
    notes = store.unpushed_notes(limit)
    if not notes:
        return {"sent": 0}
    if not base or not _headers()["X-Weekly-Token"]:
        return {"sent": 0, "detail": "no server configured"}
    try:
        r = requests.post(f"{base}/radar/import", headers=_headers(), timeout=30,
                          json={"host": socket.gethostname()[:60], "notes": notes})
        r.raise_for_status()
    except Exception as exc:
        logger.info("radar: push failed (%s); will retry", type(exc).__name__)
        return {"sent": 0, "detail": type(exc).__name__}
    store.mark_pushed([n["id"] for n in notes])
    return {"sent": len(notes)}
