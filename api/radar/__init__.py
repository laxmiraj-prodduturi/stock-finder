"""
Research radar: always-on research on the research machine, with open-source models and
real-time data, for all three strategies (AutoPilot's Daily Picks, Trade Research and Weekly
Picks holdings, the Top 50).

  watch.tick()     every few minutes: real-time quotes, new headlines scored by FinBERT,
                   technical snapshots; anything that changed goes on the queue
  worker.work()    takes the most important queued stock and has the local model write a note
                   from the facts (technicals computed in code, scored headlines, fundamentals)
  sync             the list of what to watch comes from the trading server (holdings), notes go back

Notes are recorded and measured only: nothing here changes a trade (RADAR_* settings, ta.py,
sentiment.py, worker.py).
"""
