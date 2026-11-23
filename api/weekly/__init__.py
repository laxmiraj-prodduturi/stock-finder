"""
Weekly Picks: swing picks for one trading week, researched by an open-source model running
locally (Ollama), and paper traded in their own $25,000 account.

  research machine (WEEKLY_RESEARCH_ENABLED=true, e.g. the 8 GB Mac on the home network)
      service.run()  →  dossier (real data)  →  research (local model)  →  plan (code)
                     →  saved locally  →  pushed to the trading server (WEEKLY_PUSH_URL)
  trading server (WEEKLY_IMPORT_TOKEN set, e.g. AWS)
      POST /weekly/import  →  saved  →  paper.open_week()  →  paper_loop fills / exits

The model never supplies a number that is traded: prices, stops, targets and share counts
are computed in code (plan.py) from market data.
"""
