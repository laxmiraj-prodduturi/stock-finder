"""
Sector themes with multi-year structural tailwinds (step 1 of the research prompt).

This list is an OPINION, reviewed by hand, not data, and not refreshed daily.
It decides which industries are screened and how many "sector tailwind"
points (out of 25) a stock gets. Change it deliberately; any change will
show up as entered/exited alerts on the next run.

Each theme maps Yahoo Finance industry names (as returned in `info.industry`)
to the theme. An industry belongs to at most one theme.

expected_cagr is "N/A – unverified" until a source is added next to it; the
prompt forbids unsourced numbers.

max_de is the "sector-appropriate" debt/equity ceiling used as a hard filter.
"""
from __future__ import annotations

from typing import Dict, List, Optional

UNVERIFIED = "N/A – unverified (no source added yet)"

THEMES: List[dict] = [
    {
        "id": "software",
        "name": "Cloud & enterprise software",
        "rank": 1, "tailwind_points": 25, "cycle": "mid", "max_de": 0.5,
        "driver": "Workloads keep moving to the cloud; software spend becomes recurring subscription revenue; "
                  "AI features are sold into existing customer bases.",
        "risks": "AI agents undercutting seat-based pricing; IT budget cuts in a recession; high valuations.",
        "expected_cagr": UNVERIFIED,
        "industries": ["Software - Infrastructure", "Software - Application", "Information Technology Services"],
    },
    {
        "id": "ai_semis",
        "name": "AI compute & semiconductors",
        "rank": 2, "tailwind_points": 24, "cycle": "mid-to-late", "max_de": 0.5,
        "driver": "Data-center capex for AI training and inference; more chips per car, phone and factory.",
        "risks": "Classic boom-bust capex cycle; export controls on China; customer concentration in hyperscalers.",
        "expected_cagr": UNVERIFIED,
        "industries": ["Semiconductors", "Semiconductor Equipment & Materials", "Computer Hardware",
                       "Electronic Components", "Communication Equipment", "Scientific & Technical Instruments"],
    },
    {
        "id": "power",
        "name": "Electrification & power grid",
        "rank": 3, "tailwind_points": 23, "cycle": "early-to-mid", "max_de": 1.0,
        "driver": "Electricity demand growing again after two flat decades (data centers, reshoring, EVs, heat "
                  "pumps); ageing grid needs replacement.",
        "risks": "Data-center demand forecasts proving too high; interest-rate sensitivity; permitting delays.",
        "expected_cagr": UNVERIFIED,
        "industries": ["Electrical Equipment & Parts", "Utilities - Independent Power Producers",
                       "Utilities - Renewable", "Solar"],
    },
    {
        "id": "health",
        "name": "Healthcare innovation & medtech",
        "rank": 4, "tailwind_points": 22, "cycle": "mid", "max_de": 0.75,
        "driver": "Ageing populations in the US, Europe and China; new drug classes (e.g. GLP-1); "
                  "procedures moving to minimally invasive and robotic.",
        "risks": "US drug-price negotiation and tariff policy; patent cliffs; single-product dependence.",
        "expected_cagr": UNVERIFIED,
        "industries": ["Medical Devices", "Medical Instruments & Supplies", "Diagnostics & Research",
                       "Drug Manufacturers - General", "Biotechnology", "Health Information Services"],
    },
    {
        "id": "payments",
        "name": "Digital payments & financial data",
        "rank": 5, "tailwind_points": 20, "cycle": "mid-to-late", "max_de": 2.5,
        "driver": "Cash and checks keep shifting to card and digital payments worldwide; markets and data "
                  "move to subscription and exchange-fee models.",
        "risks": "Interchange regulation; real-time bank payment rails; antitrust. Buybacks shrink book equity, "
                 "so the debt/equity limit is wider here.",
        "expected_cagr": UNVERIFIED,
        "industries": ["Credit Services", "Financial Data & Stock Exchanges"],
    },
    {
        "id": "defense",
        "name": "Aerospace & defense",
        "rank": 6, "tailwind_points": 19, "cycle": "mid", "max_de": 1.0,
        "driver": "NATO and allied defense budgets rising; record commercial aircraft backlogs; space launch.",
        "risks": "Budget politics and continuing resolutions; fixed-price contract losses; supply-chain limits.",
        "expected_cagr": UNVERIFIED,
        "industries": ["Aerospace & Defense"],
    },
    {
        "id": "infrastructure",
        "name": "Infrastructure & reshoring",
        "rank": 7, "tailwind_points": 18, "cycle": "mid", "max_de": 1.0,
        "driver": "US public infrastructure spending; factories moving back onshore; data-center and "
                  "fab construction.",
        "risks": "Fiscal stimulus fading; high rates slowing construction; cyclical end markets.",
        "expected_cagr": UNVERIFIED,
        "industries": ["Engineering & Construction", "Building Products & Equipment",
                       "Specialty Industrial Machinery", "Industrial Distribution", "Infrastructure Operations"],
    },
    {
        "id": "internet",
        "name": "Internet platforms & digital commerce",
        "rank": 8, "tailwind_points": 18, "cycle": "mid-to-late", "max_de": 0.5,
        "driver": "Advertising and retail keep moving online; platforms monetize AI through ads and cloud.",
        "risks": "Antitrust remedies; privacy rules; AI search changing ad economics.",
        "expected_cagr": UNVERIFIED,
        "industries": ["Internet Content & Information", "Internet Retail", "Electronic Gaming & Multimedia"],
    },
]

_BY_INDUSTRY: Dict[str, dict] = {}
for _t in THEMES:
    for _ind in _t["industries"]:
        assert _ind not in _BY_INDUSTRY, f"{_ind} is in two themes"
        _BY_INDUSTRY[_ind] = _t
_BY_ID = {t["id"]: t for t in THEMES}


def theme_for(industry: Optional[str]) -> Optional[dict]:
    return _BY_INDUSTRY.get(industry or "")


def by_id(theme_id: str) -> dict:
    return _BY_ID[theme_id]


def public() -> List[dict]:
    return [{k: v for k, v in t.items()} for t in THEMES]
