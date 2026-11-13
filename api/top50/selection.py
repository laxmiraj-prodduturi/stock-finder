"""
Pick the 50, assign tiers, and explain what changed since the last run.

Pure functions, no I/O.

Churn control (so alerts mean something)
- A stock already on the list stays while it passes every filter and ranks
  within KEEP_RANK (60). A stock not on the list enters when it ranks within
  ENTER_RANK (40), or later fills a slot that someone else freed.
- Without this buffer, stocks scored around #50 would swap in and out on
  ordinary daily price noise, and every swap would be an alert.

Limits from the prompt
- No theme above 25% of the list (MAX_PER_THEME = 12 of 50).
- Tiers: Core 15 / Growth 20 / Emerging 15 (the prompt's 10/12/8 scaled to 50).
"""
from __future__ import annotations

from typing import Dict, List, Optional

LIST_SIZE = 50
ENTER_RANK = 40
KEEP_RANK = 60
MAX_PER_THEME = 12
TIER_SIZES = {"core": 15, "growth": 20, "emerging": 15}

COMPONENT_LABEL = {
    "sector": "Sector", "growth": "Growth", "quality": "Quality", "moat": "Moat",
    "management": "Mgmt", "valuation": "Valuation",
}


def rank_candidates(evals: Dict[str, dict]) -> List[str]:
    """Eligible symbols: full passes first, then near-misses; best score first within each
    (ties: larger company first)."""
    ok = [s for s, e in evals.items() if not e["failures"]]
    ok.sort(key=lambda s: (evals[s].get("status") == "near_miss", -evals[s]["score"]["total"],
                           -(evals[s]["metrics"].get("market_cap") or 0), s))
    return ok


def select(evals: Dict[str, dict], previous: List[str]) -> dict:
    """{'members': [symbols in list order], 'ranks': {sym: raw rank}, 'cap_blocked': {sym: theme}}"""
    ranked = rank_candidates(evals)
    ranks = {s: i + 1 for i, s in enumerate(ranked)}
    prev = set(previous)

    strong = [s for s in ranked if (s in prev and ranks[s] <= KEEP_RANK) or ranks[s] <= ENTER_RANK]
    members: List[str] = []
    per_theme: Dict[str, int] = {}
    cap_blocked: Dict[str, str] = {}

    def _try(sym: str) -> None:
        theme = evals[sym]["theme_id"]
        if per_theme.get(theme, 0) >= MAX_PER_THEME:
            cap_blocked.setdefault(sym, theme)
            return
        per_theme[theme] = per_theme.get(theme, 0) + 1
        members.append(sym)

    for s in strong:
        if len(members) < LIST_SIZE:
            _try(s)
    for s in ranked:
        if len(members) >= LIST_SIZE:
            break
        if s not in members and s not in cap_blocked and s not in strong:
            if s in prev and ranks[s] > KEEP_RANK:
                continue  # a member that fell this far is out, even if a slot is free
            _try(s)

    members.sort(key=lambda s: ranks[s])
    return {"members": members, "ranks": ranks, "cap_blocked": cap_blocked}


def assign_tiers(members: List[str], evals: Dict[str, dict]) -> Dict[str, str]:
    """Core: large caps with the strongest quality+moat+management.
    Emerging: smaller and flagged names. Growth: the rest."""
    def comp(s, *names):
        return sum(evals[s]["score"]["components"][n] for n in names)

    tiers: Dict[str, str] = {}
    large = [s for s in members if (evals[s]["metrics"].get("market_cap") or 0) >= 10e9]
    large.sort(key=lambda s: -comp(s, "quality", "moat", "management"))
    for s in large[:TIER_SIZES["core"]]:
        tiers[s] = "core"
    rest = [s for s in members if s not in tiers]
    rest.sort(key=lambda s: ((evals[s]["metrics"].get("market_cap") or 0) >= 10e9,
                             -len(evals[s]["score"]["flags"]),
                             evals[s]["metrics"].get("market_cap") or 0))
    for s in rest[:TIER_SIZES["emerging"]]:
        tiers[s] = "emerging"
    for s in rest[TIER_SIZES["emerging"]:]:
        tiers[s] = "growth"
    return tiers


# ── change reasons ───────────────────────────────────────────────────────────

def _component_moves(new: Optional[dict], old: Optional[dict], top: int = 2) -> List[str]:
    if not new or not old:
        return []
    nc, oc = new["score"]["components"], old["score"]["components"]
    deltas = sorted(((nc[k] - oc.get(k, 0), k) for k in nc), key=lambda x: -abs(x[0]))
    out = []
    for d, k in deltas[:top]:
        if abs(d) < 0.25:
            break
        out.append(f"{COMPONENT_LABEL[k]} {d:+.1f} ({new['score']['notes'][k]})")
    return out


def _strengths(e: dict, top: int = 2) -> List[str]:
    from api.top50.scoring import WEIGHTS
    comps = e["score"]["components"]
    best = sorted((k for k in comps if k != "sector"), key=lambda k: -comps[k] / WEIGHTS[k])[:top]
    return [f"{COMPONENT_LABEL[k]} {comps[k]:.1f}/{WEIGHTS[k]} ({e['score']['notes'][k]})" for k in best]


def explain_entry(sym: str, rank: int, new: dict, old: Optional[dict], old_rank: Optional[int]) -> str:
    head = f"Entered at #{rank} with score {new['score']['total']:.1f}/100"
    if old is None:
        tail = "First time it was scored (new data or newly in a theme). Strongest: " + "; ".join(_strengths(new))
    elif old["failures"]:
        tail = "Now passes every filter; yesterday it failed: " + "; ".join(old["failures"][:2])
    else:
        moves = _component_moves(new, old)
        was = f"was #{old_rank}" if old_rank else "was unranked"
        tail = (f"{was}, score {old['score']['total']:.1f} → {new['score']['total']:.1f}"
                + (". Biggest changes: " + "; ".join(moves) if moves else ""))
    return f"{head}. {tail}."


def explain_exit(sym: str, new: Optional[dict], old: Optional[dict], new_rank: Optional[int],
                 old_rank: Optional[int], cap_theme: Optional[str]) -> str:
    if new is None:
        return "No longer in the screened universe (index membership or ticker change)."
    if new["failures"]:
        return "Failed a filter: " + "; ".join(new["failures"][:3]) + "."
    if cap_theme:
        return (f"Still qualifies (#{new_rank}) but its theme already has {MAX_PER_THEME} stronger stocks "
                f"(25% sector cap).")
    moves = _component_moves(new, old)
    score_txt = (f"score {old['score']['total']:.1f} → {new['score']['total']:.1f}" if old
                 else f"score {new['score']['total']:.1f}")
    if new_rank and new_rank > KEEP_RANK:
        why = f"Fell to #{new_rank} (outside the top {KEEP_RANK} buffer), {score_txt}"
    else:
        why = f"Pushed out by higher-scoring entrants (now #{new_rank}, {score_txt})"
    return why + (". Biggest changes: " + "; ".join(moves) if moves else "") + "."


def diff(prev_members: List[str], members: List[str], evals: Dict[str, dict], prev_evals: Dict[str, dict],
         ranks: Dict[str, int], prev_ranks: Dict[str, int], cap_blocked: Dict[str, str]) -> List[dict]:
    changes = []
    prev = set(prev_members)
    for i, s in enumerate(members, 1):
        if s not in prev:
            changes.append({"symbol": s, "change": "entered", "rank": i,
                            "reason": explain_entry(s, i, evals[s], prev_evals.get(s), prev_ranks.get(s))})
    for s in prev_members:
        if s not in members:
            changes.append({"symbol": s, "change": "exited", "rank": ranks.get(s),
                            "reason": explain_exit(s, evals.get(s), prev_evals.get(s), ranks.get(s),
                                                   prev_ranks.get(s), cap_blocked.get(s))})
    return changes
