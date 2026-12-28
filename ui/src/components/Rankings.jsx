import { useEffect, useState } from 'react'
import { Badge, Banner, Card, Empty, Loading, PageHeader, pct, trend } from '../ui/kit'

// Daily five-factor ranking of the 100 largest companies. Data: GET /rankings (api/rankings.py).

const FACTORS = ['momentum', 'trend', 'value', 'quality', 'growth']
const SEEN = 'rankings-seen'

export const readSeen = () => { try { return localStorage.getItem(SEEN) } catch { return null } }

/** Top-10 names that were not in the top 10 on the day the user last looked. */
export function newSince(data, seen) {
  if (!data?.ready || !seen || seen >= data.date) return []
  const then = data.history.find(h => h.date <= seen)
  return then ? data.history[0].top.filter(s => !then.top.includes(s)) : []
}

function Change({ row }) {
  if (row.new) return <Badge kind="good">NEW</Badge>
  if (!row.change) return <span className="k-muted">–</span>
  return <span className={row.change > 0 ? 'k-good' : 'k-bad'}>{row.change > 0 ? '▲' : '▼'} {Math.abs(row.change)}</span>
}

// 0 = worst of the 100, 100 = best
function Factor({ value }) {
  if (value == null) return <td className="k-num k-muted">–</td>
  const hue = value >= 50 ? '63, 185, 80' : '248, 81, 73'
  return <td className="k-num" style={{ background: `rgba(${hue}, ${Math.abs(value - 50) / 140})` }}>{value}</td>
}

// where today's price sits between the 52-week low and high
function Range({ row }) {
  const { price, high_52w: high, low_52w: low } = row
  if (high == null || low == null) return <td className="k-muted">–</td>
  const at = high > low ? Math.min(100, Math.max(0, (price - low) / (high - low) * 100)) : 100
  return (
    <td style={{ minWidth: 112 }} title={`${at.toFixed(0)}% of the way from the low to the high`}>
      <div style={{ position: 'relative', height: 4, borderRadius: 2, background: 'var(--muted)', opacity: 0.8 }}>
        <span style={{ position: 'absolute', left: `calc(${at}% - 4px)`, top: -2, width: 8, height: 8,
                       borderRadius: 4, background: '#58a6ff' }} />
      </div>
      <div className="k-muted" style={{ display: 'flex', justifyContent: 'space-between', fontSize: 11 }}>
        <span>${low}</span><span>${high}</span>
      </div>
      <div style={{ fontSize: 11 }}>{price >= high ? 'at the high' : `${((1 - price / high) * 100).toFixed(1)}% below high`}</div>
    </td>
  )
}

export default function Rankings({ data, error, onSeen }) {
  const [only, setOnly] = useState('all')
  const [seen] = useState(readSeen)          // as it was when the page was opened

  useEffect(() => {
    if (!data?.ready) return
    try { localStorage.setItem(SEEN, data.date) } catch { /* ignore */ }
    onSeen?.(data.date)
  }, [data, onSeen])

  if (error && !data) return <Banner kind="bad" title="Could not load the rankings.">{error}</Banner>
  if (!data) return <Loading />

  const header = (
    <PageHeader title="Stock rankings" subtitle={data.ready
      ? `The 100 largest companies on five factors · as of the ${data.date} close, compared with ${data.previous || '–'}`
      : 'The 100 largest companies on five factors'} />
  )
  if (!data.ready) {
    return <>{header}<Empty title="No ranking yet">
      {data.enabled ? 'The first one takes a few minutes to build.' : 'Switched off here (RANKINGS is not set).'}
    </Empty></>
  }

  const fresh = newSince(data, seen)
  const shown = data.rows.filter(r => only === 'all' ? true : only === 'top' ? r.rank <= 10
    : r.entered_top || r.new || Math.abs(r.change || 0) >= 5)
  const moves = list => list.length
    ? list.map(r => `${r.symbol} ${r.change > 0 ? '▲' : '▼'}${Math.abs(r.change)}`).join('   ')
    : 'none'

  return (
    <>
      {header}
      <Banner kind="warn" title="A ranking to watch, not buy or sell advice.">
        Tested on 2017–2026, the top 10 did not reliably beat SPY: only 49% of them did over three months.
      </Banner>
      {fresh.length > 0 && (
        <Banner kind="good" title="New in the top 10 since you last looked:">{fresh.join(', ')}</Banner>
      )}
      <Card title="What changed" aside={`since ${data.previous || '–'}`}>
        <p>Entered the top 10: {data.entered.length
          ? data.entered.map(s => <span key={s}><Badge kind="good">{s}</Badge> </span>) : <span className="k-muted">none</span>}</p>
        <p>Left the top 10: {data.left.length
          ? data.left.map(s => <span key={s}><Badge kind="bad">{s}</Badge> </span>) : <span className="k-muted">none</span>}</p>
        <p>Biggest climbers: <span className="k-good">{moves(data.climbers)}</span></p>
        <p>Biggest fallers: <span className="k-bad">{moves(data.fallers)}</span></p>
      </Card>
      <Card title="Ranking" aside="Factor scores: 100 is the best of the group">
        <p>
          {[['all', 'All'], ['top', 'Top 10'], ['changed', 'Changed (new or 5+ places)']].map(([id, label]) => (
            <button key={id} type="button" className={`k-btn k-btn--sm ${only === id ? 'k-btn--primary' : ''}`}
                    aria-pressed={only === id} onClick={() => setOnly(id)} style={{ marginRight: 8 }}>{label}</button>
          ))}
        </p>
        <div className="k-table-wrap">
          <table className="k-table rank-table">
            <thead><tr><th className="k-num">Rank</th><th>Day</th><th className="k-num">Week</th><th>Stock</th>
              <th className="k-num">Score</th>{FACTORS.map(f => <th key={f} className="k-num">{f[0].toUpperCase() + f.slice(1)}</th>)}
              <th className="k-num">Price</th><th>52-week range</th></tr></thead>
            <tbody>
              {shown.map(r => (
                <tr key={r.symbol}>
                  <td className="k-num">{r.rank}</td>
                  <td><Change row={r} /></td>
                  <td className={`k-num k-${trend(r.week_change)}`}>{r.week_change ? `${r.week_change > 0 ? '+' : ''}${r.week_change}` : '–'}</td>
                  <td>
                    <strong>{r.symbol}</strong>{' '}
                    {r.entered_top && <div><Badge kind="good">NEW IN TOP 10</Badge></div>}
                    {!r.entered_top && r.days_in_top > 1 && <div className="k-muted" style={{ fontSize: 11 }}>top 10 · {r.days_in_top} days</div>}
                  </td>
                  <td className="k-num"><strong>{r.score}</strong></td>
                  {FACTORS.map(f => <Factor key={f} value={r[f]} />)}
                  <td className="k-num">${r.price}</td>
                  <Range row={r} />
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      </Card>
      <Card title="How the top 10 has done" aside="first ranking of each month, followed to today">
        {data.record.length ? (
          <div className="k-table-wrap">
            <table className="k-table">
              <thead><tr><th>From</th><th>Stocks</th><th className="k-num">Top 10</th><th className="k-num">SPY</th></tr></thead>
              <tbody>
                {data.record.map(m => (
                  <tr key={m.date}>
                    <td className="k-muted">{m.date}</td><td>{m.symbols.join(' ')}</td>
                    <td className={`k-num k-${trend(m.top_pct)}`}>{pct(m.top_pct)}</td>
                    <td className={`k-num k-${trend(m.spy_pct)}`}>{pct(m.spy_pct)}</td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        ) : <Empty title="Nothing to show yet">The record starts with the first live ranking.</Empty>}
      </Card>
    </>
  )
}
