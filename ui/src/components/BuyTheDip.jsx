import { useCallback, useEffect, useState } from 'react'
import { Badge, Banner, Card, Empty, Loading, PageHeader, Stat, pct, signedUsd, trend, usd } from '../ui/kit'

// The Buy the Dip paper account against SPY and XLG. Data: GET /dip (api/dip_paper.py).

const VERDICT = { buy: 'good', skip: 'bad', unclear: 'warn' }

// The second account follows Claude's vetoes; every stored report can be opened here.
function ResearchCheck({ research: x }) {
  const acct = x.account
  return (
    <Card title="Research check"
          aside={`${x.on ? '' : 'Off here · '}${usd(x.spent)} of ${usd(x.budget, 0)} spent on research`}>
      {acct ? (
        <p>Account that skips what research rejects: <strong>{usd(acct.value)}</strong> ({pct(acct.return_pct)}) since {acct.since}.
          {' '}Holds {acct.symbols.join(', ') || 'no dip stocks'}.</p>
      ) : <p className="k-muted">The second paper account starts with the first research run.</p>}
      {x.reports.map(r => (
        <details key={r.id}>
          <summary>
            <strong>{r.symbol}</strong> <Badge kind={VERDICT[r.verdict]}>{r.verdict}</Badge>{' '}
            {r.confidence && <span className="k-muted">{r.confidence} confidence · </span>}
            <span className="k-muted">{r.date} · {r.below_pct}% below its high</span> — {r.summary}
          </summary>
          <p><strong>Why it fell:</strong> {r.why_it_fell}</p>
          <strong>In favour</strong>
          <ul>{r.in_favour.map((t, i) => <li key={i}>{t}</li>)}</ul>
          <strong>Against</strong>
          <ul>{r.against.map((t, i) => <li key={i}>{t}</li>)}</ul>
          <strong>Sources</strong>
          <ul>{r.sources.map((s, i) => <li key={i}><a href={s.url} target="_blank" rel="noreferrer">{s.title}</a></li>)}</ul>
        </details>
      ))}
    </Card>
  )
}

export default function BuyTheDip() {
  const [data, setData] = useState(null)
  const [error, setError] = useState(null)
  const load = useCallback(async () => {
    try {
      const res = await fetch('/dip')
      if (!res.ok) throw new Error(`HTTP ${res.status}`)
      setData(await res.json()); setError(null)
    } catch (e) { setError(String(e.message || e)) }
  }, [])
  useEffect(() => { load(); const t = setInterval(load, 120_000); return () => clearInterval(t) }, [load])

  if (error && !data) return <Banner kind="bad" title="Could not load Buy the Dip.">{error}</Banner>
  if (!data) return <Loading />

  const r = data.rules
  const subtitle = `${usd(r.start_cash, 0)} paper money · buys a top-${r.universe} company ${r.dip_pct}% below its 52-week high, `
    + `sells at +${r.gain_pct}%, rebalances each quarter, at most ${r.max_positions} stocks, idle money in SPY`
  const a = data.alerts

  return (
    <>
      <PageHeader title="Buy the Dip" subtitle={subtitle} />
      <Banner kind="warn" title="An experiment, not a proven strategy.">
        In a 2017–2026 backtest these rules made about 11% a year; holding SPY made about 14%.
      </Banner>
      {data.note && <Card title="This week" aside={`AI note, ${data.note.date}`}><p>{data.note.text}</p></Card>}
      {!data.started ? (
        <Empty title="Not started yet">
          {data.enabled ? 'The first run is the next trading day after 10:00 ET.' : 'Switched off here (DIP_PAPER is not set).'}
        </Empty>
      ) : (
        <>
          <div className="k-grid k-grid--3">
            <Card title="Buy the Dip">
              <Stat label="Value" value={usd(data.value)} sub={pct(data.return_pct)} tone={trend(data.return_pct)} />
            </Card>
            <Card title="Same money in SPY">
              <Stat label="Return" value={pct(data.spy_return_pct)} tone={trend(data.spy_return_pct)} />
            </Card>
            <Card title="Same money in XLG (top 50)">
              <Stat label="Return" value={pct(data.xlg_return_pct)} tone={trend(data.xlg_return_pct)} />
            </Card>
          </div>
          <Card title={`Holdings (${data.positions.length} of ${r.max_positions})`}
                aside={`SPY ${usd(data.spy_value, 0)} · cash ${usd(data.cash, 0)} · since ${data.since}, updated ${data.as_of}`}>
            {data.positions.length ? (
              <div className="k-table-wrap">
                <table className="k-table">
                  <thead><tr><th>Stock</th><th>Bought</th><th className="k-num">Shares</th><th className="k-num">Cost</th>
                    <th className="k-num">Price</th><th className="k-num">Value</th><th className="k-num">Gain</th></tr></thead>
                  <tbody>
                    {data.positions.map(p => (
                      <tr key={p.symbol}>
                        <td><strong>{p.symbol}</strong></td><td className="k-muted">{p.since}</td>
                        <td className="k-num">{p.shares}</td><td className="k-num">{usd(p.cost)}</td>
                        <td className="k-num">{usd(p.price)}</td><td className="k-num">{usd(p.value)}</td>
                        <td className={`k-num k-${trend(p.gain_pct)}`}>{pct(p.gain_pct, 1)}</td>
                      </tr>
                    ))}
                  </tbody>
                </table>
              </div>
            ) : <Empty title="No dip stocks yet">All the money is in SPY until a top-{r.universe} company falls far enough.</Empty>}
          </Card>
          <Card title="Closest to a buy"
                aside={data.spy_below == null ? null : `SPY is ${data.spy_below}% below its 52-week high`}>
            <div className="k-table-wrap">
              <table className="k-table">
                <thead><tr><th>Stock</th><th className="k-num">Below 52-week high</th><th>Status</th></tr></thead>
                <tbody>
                  {data.closest.map(c => (
                    <tr key={c.symbol}>
                      <td><strong>{c.symbol}</strong></td><td className="k-num">{c.below_pct}%</td>
                      <td className="k-muted">
                        {c.below_pct < r.dip_pct ? `needs ${(r.dip_pct - c.below_pct).toFixed(1)} points more`
                          : data.positions.length >= r.max_positions ? 'qualifies, but all places are taken'
                            : 'qualifies at the next run'}
                      </td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>
          </Card>
          <Card title="Trades">
            <div className="k-table-wrap">
              <table className="k-table">
                <thead><tr><th>Date</th><th>Side</th><th>Stock</th><th className="k-num">Shares</th>
                  <th className="k-num">Price</th><th>Why</th></tr></thead>
                <tbody>
                  {data.trades.map((t, i) => (
                    <tr key={i}>
                      <td className="k-muted">{t.date}</td><td>{t.side}</td><td><strong>{t.symbol}</strong></td>
                      <td className="k-num">{t.shares}</td><td className="k-num">{usd(t.price)}</td><td>{t.why}</td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>
          </Card>
          <span className="k-muted">Difference from SPY so far: {signedUsd(data.value - data.days[data.days.length - 1].spy)}. Prices only; dividends are not counted.</span>
        </>
      )}
      <ResearchCheck research={data.research} />
      <Card title="Unusual sell-offs"
            aside={`${a.on ? '' : 'Checks are off here · '}down ${a.min_drop_pct}%+ and ${a.min_times}× its usual move`}>
        {a.recent.length ? (
          <div className="k-table-wrap">
            <table className="k-table">
              <thead><tr><th>Date</th><th>Stock</th><th className="k-num">Move</th><th className="k-num">× usual</th>
                <th>Likely cause</th></tr></thead>
              <tbody>
                {a.recent.map(e => (
                  <tr key={e.date + e.symbol}>
                    <td className="k-muted">{e.date}</td><td><strong>{e.symbol}</strong></td>
                    <td className="k-num k-bad">{pct(e.move_pct, 1)}</td><td className="k-num">{e.times_usual}</td>
                    <td>{e.note || e.headlines[0] || <span className="k-muted">No headlines found</span>}</td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        ) : <Empty title="None yet">An alert is information only; the account buys on its own {r.dip_pct}% rule.</Empty>}
      </Card>
    </>
  )
}
