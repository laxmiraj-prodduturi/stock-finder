import { useCallback, useEffect, useState } from 'react'

const box = {
  background: 'var(--bg-card)', border: '1px solid var(--border)', borderRadius: 'var(--radius)',
  padding: '14px 16px', marginBottom: 14,
}
const th = { textAlign: 'left', padding: '6px 8px', color: 'var(--muted)', fontWeight: 600, fontSize: 11,
  textTransform: 'uppercase', letterSpacing: 0.4, whiteSpace: 'nowrap', borderBottom: '1px solid var(--border)' }
const td = { padding: '7px 8px', borderBottom: '1px solid rgba(255,255,255,0.04)', verticalAlign: 'top',
  fontVariantNumeric: 'tabular-nums', fontSize: 13 }
const input = { background: 'var(--bg-form)', color: 'var(--text)', border: '1px solid var(--border)',
  borderRadius: 6, padding: '6px 8px', fontSize: 13 }
const SCORE_COLS = [
  ['quality', 'Quality 20'], ['growth_profitability_fcf', 'Growth/FCF 20'], ['valuation', 'Valuation 20'],
  ['balance_sheet', 'Balance 15'], ['catalysts', 'Catalysts 10'], ['downside_resilience', 'Downside 10'],
  ['portfolio_fit', 'Fit 5'],
]

const usd = v => (v == null || !Number.isFinite(Number(v))) ? 'N/A'
  : `$${Number(v).toLocaleString(undefined, { minimumFractionDigits: 2, maximumFractionDigits: 2 })}`
const pct = v => (v == null || !Number.isFinite(Number(v))) ? 'N/A' : `${(Number(v) * 100).toFixed(1)}%`
const when = s => s ? new Date(s).toLocaleString() : 'N/A'

function H({ children }) {
  return <div style={{ fontWeight: 700, color: '#fff', marginBottom: 8 }}>{children}</div>
}

function List({ items }) {
  if (!items?.length) return <div style={{ color: 'var(--muted)', fontSize: 13 }}>None given.</div>
  return <ul style={{ margin: 0, paddingLeft: 18, fontSize: 13, lineHeight: 1.55 }}>{items.map((x, i) => <li key={i}>{x}</li>)}</ul>
}

// ── order controls ───────────────────────────────────────────────────────────

function OrderControls({ pid, symbol, side, shares, limit, brokerMode, placed }) {
  const [duration, setDuration] = useState('day')
  const [preview, setPreview] = useState(null)
  const [result, setResult] = useState(null)
  const [error, setError] = useState(null)
  const [busy, setBusy] = useState(false)

  async function send(isPreview) {
    if (!isPreview) {
      const msg = `${brokerMode === 'live' ? 'LIVE ACCOUNT — real money.\n\n' : brokerMode === 'paper' ? 'PAPER account (simulated, no real money).\n\n' : 'Sandbox account.\n\n'}`
        + `Place a ${duration.toUpperCase()} limit order to ${side.toUpperCase()} ${shares} ${symbol} at $${limit}?`
      if (!window.confirm(msg)) return
    }
    setBusy(true); setError(null)
    try {
      const res = await fetch(`/trade-research/proposals/${pid}/order`, {
        method: 'POST', headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ symbol, side, preview: isPreview, duration }),
      })
      const d = await res.json()
      if (!res.ok) throw new Error(typeof d.detail === 'string' ? d.detail : JSON.stringify(d.detail))
      isPreview ? setPreview(d) : setResult(d)
    } catch (e) { setError(e.message) } finally { setBusy(false) }
  }

  if (placed) {
    return <div style={{ fontSize: 13, color: 'var(--green)' }}>✓ Order placed (id {placed.order_id || 'pending'}, {placed.duration}) at {when(placed.at)}.</div>
  }
  if (shares < 1) return <div style={{ fontSize: 13, color: 'var(--muted)' }}>No whole shares to order.</div>
  const pv = preview?.tradier?.order
  return (
    <div style={{ marginTop: 10, padding: 10, borderRadius: 8, border: '1px solid var(--border)' }}>
      <div style={{ display: 'flex', gap: 8, alignItems: 'center', flexWrap: 'wrap' }}>
        <span style={{ fontSize: 13 }}>
          {side.toUpperCase()} <strong>{shares}</strong> {symbol} · limit <strong>{usd(limit)}</strong>
        </span>
        <select value={duration} onChange={e => { setDuration(e.target.value); setPreview(null) }} style={input}>
          <option value="day">Day order</option>
          <option value="gtc">Good till cancelled</option>
        </select>
        <button className="ap-btn" disabled={busy} onClick={() => send(true)} style={{ fontSize: 12, padding: '5px 10px' }}>
          {busy && !preview ? 'Checking…' : '1. Preview with broker'}
        </button>
        <button className="ap-btn" disabled={busy || !preview || !!result} onClick={() => send(false)}
          style={{ fontSize: 12, padding: '5px 10px', background: preview ? 'rgba(255,77,106,0.18)' : undefined }}>
          2. Place limit order
        </button>
        <span style={{ fontSize: 11, fontWeight: 700, color: brokerMode === 'live' ? 'var(--red)' : brokerMode === 'paper' ? 'var(--blue)' : 'var(--yellow)' }}>
          {brokerMode === 'live' ? 'LIVE ACCOUNT' : brokerMode === 'paper' ? 'PAPER' : 'SANDBOX'}
        </span>
      </div>
      {pv && (
        <div style={{ fontSize: 12, color: 'var(--muted)', marginTop: 6 }}>
          {brokerMode === 'paper' ? 'Paper preview' : 'Broker preview'}: {pv.status || 'ok'} · cost {usd(pv.cost ?? pv.order_cost)} · commission {usd(pv.commission)}
          {pv.would_fill_now != null && <> · {pv.would_fill_now ? 'would fill now at the live price' : 'would wait until the price reaches the limit'}</>}
          {pv.result === false && <span style={{ color: 'var(--red)' }}> · broker says it would be rejected</span>}
        </div>
      )}
      {result && <div style={{ fontSize: 13, color: 'var(--green)', marginTop: 6 }}>✓ Order sent (id {result.order_id || 'pending'}){result.tradier?.order?.status ? `, ${result.tradier.order.status}` : ''}{result.tradier?.order?.fill_price ? ` at ${usd(result.tradier.order.fill_price)}` : ''}.</div>}
      {error && <div style={{ fontSize: 13, color: 'var(--red)', marginTop: 6 }}>{error}</div>}
    </div>
  )
}

// ── proposal ─────────────────────────────────────────────────────────────────

function Proposal({ p, brokerMode }) {
  if (p.status === 'running') return <div style={box}>Research is running: Claude is reading filings and news. This takes about 3–8 minutes; the result appears here when it's done.</div>
  if (p.status === 'failed') return <div style={box}><span style={{ color: 'var(--red)' }}>Research failed:</span> {p.error}</div>
  const pr = p.proposal || {}, sz = p.sizing || {}, d = pr.decision || {}
  const buy = sz.buy
  const placed = (sym, side) => (p.orders || []).find(o => o.symbol === sym && o.side === side && !o.preview)
  const isBuy = p.decision === 'BUY'
  return (
    <>
      <div style={{ ...box, borderColor: isBuy ? 'rgba(0,214,143,0.5)' : 'rgba(255,201,64,0.5)' }}>
        <div style={{ fontSize: 22, fontWeight: 800, color: isBuy ? 'var(--green)' : 'var(--yellow)' }}>
          {isBuy ? `BUY ${p.ticker}` : 'WAIT / NO BUY'}
        </div>
        <div style={{ fontSize: 14, marginTop: 6, lineHeight: 1.5 }}>{d.summary}</div>
        {d.what_would_change_it && <div style={{ fontSize: 13, color: 'var(--muted)', marginTop: 6 }}><strong>What would change this:</strong> {d.what_would_change_it}</div>}
        <div style={{ fontSize: 12, color: 'var(--muted)', marginTop: 8 }}>
          Researched {pr.research_timestamp || when(p.created_at)} · {p.usage?.model} · {p.usage?.web_searches ?? 0} web searches · cost ≈ {usd(p.usage?.est_cost_usd)}
        </div>
        {pr.rating_check && <div style={{ fontSize: 12, color: 'var(--muted)', marginTop: 4 }}><strong>Rating check:</strong> {pr.rating_check}</div>}
        {(sz.notes || []).map(n => <div key={n} style={{ fontSize: 12, color: 'var(--yellow)', marginTop: 4 }}>⚠ {n}</div>)}
      </div>

      {buy && (
        <div style={box}>
          <H>Purchase plan</H>
          <table style={{ borderCollapse: 'collapse', fontSize: 13 }}><tbody>
            {[
              ['Current price', `${usd(buy.current_price)} (as of ${when(buy.price_as_of)})`],
              ['Justified entry range', `${usd(pr.purchase_plan?.entry_low)} – ${usd(pr.purchase_plan?.entry_high)}`],
              ['Proposed limit price', usd(buy.limit_price)],
              ['Settled cash × 10%', `${usd(sz.settled_cash)} × 10% = ${usd(sz.budget)}`],
              ['Whole shares', `${buy.shares}  (${sz.formula})`],
              ['Estimated cost', usd(buy.estimated_cost)],
              ['Unspent allocation', usd(buy.unspent)],
              ['Cash after purchase', usd(buy.cash_after)],
              ['Position after purchase', buy.position_pct_after != null ? `${buy.position_pct_after}% of portfolio${buy.already_owned_shares ? ` (incl. ${buy.already_owned_shares} shares already owned)` : ''}` : 'portfolio value not reported'],
            ].map(([k, v]) => <tr key={k}><td style={{ ...td, color: 'var(--muted)' }}>{k}</td><td style={td}>{v}</td></tr>)}
          </tbody></table>
          {pr.purchase_plan?.rationale && <div style={{ fontSize: 13, marginTop: 8 }}>{pr.purchase_plan.rationale}</div>}
          <OrderControls pid={p.id} symbol={buy.symbol} side="buy" shares={buy.shares} limit={buy.limit_price}
            brokerMode={brokerMode} placed={placed(buy.symbol, 'buy')} />
        </div>
      )}

      <div style={{ ...box, padding: 0, overflowX: 'auto' }}>
        <div style={{ padding: '12px 16px 4px' }}><H>Candidate comparison</H></div>
        <table style={{ width: '100%', borderCollapse: 'collapse' }}>
          <thead><tr>{['Stock', 'Weighted', ...SCORE_COLS.map(c => c[1]), 'Key strength', 'Key risk', 'Data gaps'].map(h => <th key={h} style={th}>{h}</th>)}</tr></thead>
          <tbody>
            {[...(pr.comparison || [])].sort((a, b) => b.weighted_score - a.weighted_score).map(c => (
              <tr key={c.symbol} style={{ background: c.symbol === p.ticker ? 'rgba(0,214,143,0.06)' : undefined }}>
                <td style={{ ...td, fontWeight: 700, color: '#fff' }} title={c.score_notes}>{c.symbol}</td>
                <td style={{ ...td, fontWeight: 700 }}>{c.weighted_score}</td>
                {SCORE_COLS.map(([k]) => <td key={k} style={td}>{c.scores?.[k]}</td>)}
                <td style={{ ...td, minWidth: 180 }}>{c.key_strength}</td>
                <td style={{ ...td, minWidth: 180 }}>{c.key_risk}</td>
                <td style={{ ...td, minWidth: 140, color: 'var(--muted)' }}>{c.data_gaps}</td>
              </tr>
            ))}
          </tbody>
        </table>
        <div style={{ fontSize: 11, color: 'var(--muted)', padding: '6px 16px 10px' }}>Scores are 0–10 per factor; the weighted total out of 100 is computed by the app. Hover a symbol for Claude's score notes.</div>
      </div>

      {isBuy && (
        <div style={box}>
          <H>Investment thesis</H>
          <List items={pr.thesis} />
          <div style={{ marginTop: 14 }}><H>Valuation scenarios ({pr.valuation?.horizon})</H></div>
          <table style={{ width: '100%', borderCollapse: 'collapse' }}>
            <thead><tr>{['Scenario', 'Price range', 'Annual return', 'Assumptions'].map(h => <th key={h} style={th}>{h}</th>)}</tr></thead>
            <tbody>{(pr.valuation?.scenarios || []).map(s => (
              <tr key={s.name}><td style={{ ...td, fontWeight: 700, textTransform: 'capitalize' }}>{s.name}</td>
                <td style={td}>{usd(s.price_low)} – {usd(s.price_high)}</td><td style={td}>{s.annual_return}</td>
                <td style={{ ...td, minWidth: 260 }}>{s.assumptions}</td></tr>
            ))}</tbody>
          </table>
          {pr.valuation?.priced_in && <div style={{ fontSize: 13, marginTop: 8 }}><strong>What's already priced in:</strong> {pr.valuation.priced_in}</div>}
          <div style={{ fontSize: 11, color: 'var(--muted)', marginTop: 4 }}>Scenarios, not guarantees.</div>
        </div>
      )}

      {(sz.sells || []).length > 0 && (
        <div style={box}>
          <H>Holdings review (labelled Sell / Strong Sell)</H>
          {sz.sells.map(s => (
            <div key={s.symbol} style={{ padding: '8px 0', borderBottom: '1px solid rgba(255,255,255,0.05)' }}>
              <div style={{ fontSize: 14 }}>
                <strong style={{ color: '#fff' }}>{s.symbol}</strong>{' '}
                <span style={{ fontWeight: 700, color: s.action === 'HOLD' ? 'var(--muted)' : 'var(--red)' }}>{s.action}</span>
                <span style={{ color: 'var(--muted)', fontSize: 12 }}> · you hold {s.held_shares} · price {usd(s.current_price)}</span>
              </div>
              <div style={{ fontSize: 13, marginTop: 4 }}>{s.reasoning}</div>
              {s.action !== 'HOLD' && (
                <OrderControls pid={p.id} symbol={s.symbol} side="sell" shares={s.shares} limit={s.limit_price}
                  brokerMode={brokerMode} placed={placed(s.symbol, 'sell')} />
              )}
            </div>
          ))}
        </div>
      )}

      <div style={box}>
        <H>Risks</H>
        {pr.risks?.strongest_bear_case && <div style={{ fontSize: 13, marginBottom: 6 }}><strong>Strongest argument against:</strong> {pr.risks.strongest_bear_case}</div>}
        <div style={{ fontSize: 12, color: 'var(--muted)', marginBottom: 4 }}>Would invalidate the thesis:</div>
        <List items={pr.risks?.invalidation_triggers} />
        <div style={{ marginTop: 12 }}><H>Monitoring plan</H></div>
        <List items={pr.monitoring} />
      </div>

      <div style={box}>
        <H>Facts, estimates and assumptions</H>
        <div style={{ display: 'grid', gridTemplateColumns: 'repeat(auto-fit, minmax(220px, 1fr))', gap: 14 }}>
          <div><div style={{ fontSize: 12, color: 'var(--green)', marginBottom: 4 }}>Verified facts</div><List items={pr.facts_vs_assumptions?.verified_facts} /></div>
          <div><div style={{ fontSize: 12, color: 'var(--yellow)', marginBottom: 4 }}>Estimates</div><List items={pr.facts_vs_assumptions?.estimates} /></div>
          <div><div style={{ fontSize: 12, color: 'var(--muted)', marginBottom: 4 }}>Assumptions</div><List items={pr.facts_vs_assumptions?.assumptions} /></div>
        </div>
        {pr.data_gaps?.length > 0 && <div style={{ marginTop: 12 }}><div style={{ fontSize: 12, color: 'var(--muted)', marginBottom: 4 }}>Data gaps</div><List items={pr.data_gaps} /></div>}
      </div>

      <div style={box}>
        <H>Sources</H>
        {(pr.sources || []).length === 0 && <div style={{ fontSize: 13, color: 'var(--muted)' }}>No sources given.</div>}
        <ol style={{ margin: 0, paddingLeft: 18, fontSize: 13, lineHeight: 1.6 }}>
          {(pr.sources || []).map((s, i) => (
            <li key={i}><a href={s.url} target="_blank" rel="noreferrer" style={{ color: 'var(--blue)' }}>{s.title || s.url}</a>
              <span style={{ color: 'var(--muted)' }}> · {s.date} · {s.supports}</span></li>
          ))}
        </ol>
      </div>
    </>
  )
}

// ── paper account ────────────────────────────────────────────────────────────

function PaperPanel({ acct, orders, onChange }) {
  const sc = acct.scorecard
  const beat = sc.spy_return_pct != null ? sc.return_pct - sc.spy_return_pct : null
  async function cancel(id) {
    if (!window.confirm('Cancel this paper order?')) return
    await fetch(`/trade-research/paper/orders/${id}/cancel`, { method: 'POST' })
    onChange()
  }
  return (
    <div style={{ ...box, borderColor: 'rgba(77,143,255,0.45)' }}>
      <div style={{ display: 'flex', alignItems: 'baseline', gap: 10, flexWrap: 'wrap', marginBottom: 8 }}>
        <div style={{ fontWeight: 700, color: '#fff' }}>Paper account · test day {sc.day} of {sc.test_days}</div>
        <div style={{ fontSize: 12, color: 'var(--muted)' }}>
          Started {new Date(sc.started_at).toLocaleDateString()} with {usd(sc.starting_cash)} · test ends {sc.ends_on} · no real money
        </div>
      </div>
      <div style={{ display: 'flex', gap: 22, flexWrap: 'wrap', fontSize: 13, marginBottom: 10 }}>
        <span>Value <strong style={{ color: '#fff' }}>{usd(acct.total_value)}</strong></span>
        <span>Return <strong style={{ color: sc.return_pct >= 0 ? 'var(--green)' : 'var(--red)' }}>{sc.return_pct >= 0 ? '+' : ''}{sc.return_pct}%</strong></span>
        <span>SPY same period <strong style={{ color: '#fff' }}>{sc.spy_return_pct != null ? `${sc.spy_return_pct >= 0 ? '+' : ''}${sc.spy_return_pct}%` : 'N/A'}</strong></span>
        {beat != null && <span>vs SPY <strong style={{ color: beat >= 0 ? 'var(--green)' : 'var(--red)' }}>{beat >= 0 ? '+' : ''}{beat.toFixed(2)} pts</strong></span>}
        <span>Settled cash <strong style={{ color: '#fff' }}>{usd(acct.settled_cash)}</strong></span>
        {acct.unsettled_funds > 0 && <span style={{ color: 'var(--muted)' }}>Unsettled / reserved {usd(acct.unsettled_funds)}</span>}
      </div>
      {acct.holdings.length > 0 && (
        <table style={{ width: '100%', borderCollapse: 'collapse', marginBottom: 10 }}>
          <thead><tr>{['Holding', 'Shares', 'Avg cost', 'Price', 'Value', 'P&L'].map(h => <th key={h} style={th}>{h}</th>)}</tr></thead>
          <tbody>{acct.holdings.map(h => (
            <tr key={h.symbol}><td style={{ ...td, fontWeight: 700, color: '#fff' }}>{h.symbol}</td><td style={td}>{h.quantity}</td>
              <td style={td}>{usd(h.avg_cost)}</td><td style={td}>{usd(h.price)}</td><td style={td}>{usd(h.value)}</td>
              <td style={{ ...td, color: (h.pl ?? 0) >= 0 ? 'var(--green)' : 'var(--red)' }}>{usd(h.pl)}</td></tr>
          ))}</tbody>
        </table>
      )}
      {orders.length > 0 && (
        <details>
          <summary style={{ cursor: 'pointer', fontSize: 12, color: 'var(--muted)' }}>Paper orders ({orders.length})</summary>
          <table style={{ width: '100%', borderCollapse: 'collapse', marginTop: 6 }}>
            <thead><tr>{['Placed', 'Order', 'Limit', 'Type', 'Status', 'Fill', ''].map(h => <th key={h} style={th}>{h}</th>)}</tr></thead>
            <tbody>{orders.map(o => (
              <tr key={o.id}>
                <td style={td}>{when(o.created_at)}</td>
                <td style={td}>{o.side.toUpperCase()} {o.shares} {o.symbol}</td>
                <td style={td}>{usd(o.limit_price)}</td><td style={td}>{o.duration.toUpperCase()}</td>
                <td style={{ ...td, color: o.status === 'filled' ? 'var(--green)' : o.status === 'open' ? 'var(--yellow)' : 'var(--muted)' }} title={o.note || ''}>{o.status}</td>
                <td style={td}>{o.fill_price ? `${usd(o.fill_price)} · ${when(o.filled_at)}` : '—'}</td>
                <td style={td}>{o.status === 'open' && <button className="ap-btn" onClick={() => cancel(o.id)} style={{ fontSize: 11, padding: '2px 8px' }}>Cancel</button>}</td>
              </tr>
            ))}</tbody>
          </table>
        </details>
      )}
      <div style={{ fontSize: 11, color: 'var(--muted)', marginTop: 6 }}>
        Limit orders fill only when the real live price reaches the limit (checked every 5 minutes while the market is open). Day orders expire at the close. Sale proceeds settle the next trading day.
      </div>
    </div>
  )
}

// ── page ─────────────────────────────────────────────────────────────────────

export default function TradeResearch() {
  const [inp, setInp] = useState(null)
  const [error, setError] = useState(null)
  const [history, setHistory] = useState([])
  const [selected, setSelected] = useState(null)
  const [form, setForm] = useState({ horizon: '3–5 years', risk: 'moderate', restrictions: '', engine: null })
  const [running, setRunning] = useState(false)
  const [stage, setStage] = useState(null)
  const [msg, setMsg] = useState(null)

  const load = useCallback(async () => {
    try {
      const [a, b] = await Promise.all([fetch('/trade-research/inputs'), fetch('/trade-research/proposals')])
      const ia = await a.json(), hb = await b.json()
      if (!a.ok) throw new Error(ia.detail || `HTTP ${a.status}`)
      setInp(ia); setHistory(hb.proposals || []); setRunning(!!ia.progress?.running)
      setSelected(s => s ?? (hb.proposals?.[0]?.id ?? null))
      setError(null)
    } catch (e) { setError(e.message) }
  }, [])

  useEffect(() => { load() }, [load])

  useEffect(() => {
    if (!running) return
    const t = setInterval(async () => {
      try {
        const s = await (await fetch('/trade-research/status')).json()
        setStage(s.progress)
        if (!s.progress.running) { setRunning(false); setSelected(null); load() }
      } catch { /* keep polling */ }
    }, 4000)
    return () => clearInterval(t)
  }, [running, load])

  async function start() {
    setMsg(null)
    const res = await fetch('/trade-research/run', { method: 'POST', headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ ...form, engine: form.engine || inp.engine }) })
    const d = await res.json()
    if (d.started) {
      setRunning(true); setStage({ stage: 'starting' })
      // show the new run (as "running") instead of the previous proposal
      setTimeout(async () => {
        try {
          const hb = await (await fetch('/trade-research/proposals')).json()
          setHistory(hb.proposals || []); setSelected(hb.proposals?.[0]?.id ?? null)
        } catch { /* the poll reloads it when the run ends */ }
      }, 2500)
    } else setMsg(d.detail || 'could not start')
  }

  if (error) return <div className="error-banner">Error: {error}</div>
  if (!inp) return <div style={{ color: 'var(--muted)' }}>Loading…</div>

  const acct = inp.account
  const current = history.find(h => h.id === selected)
  const eng = form.engine || inp.engine
  const isClaude = eng === 'claude'

  return (
    <div>
      <div style={{ display: 'flex', alignItems: 'center', gap: 12, marginBottom: 12, flexWrap: 'wrap' }}>
        <div>
          <h2 style={{ fontSize: 18, color: '#fff' }}>Trade research</h2>
          <div style={{ fontSize: 12, color: 'var(--muted)' }}>
            Claude researches the Top 50's Strong Buy and Buy stocks with current filings and news, and proposes at most one buy using 10% of settled cash.
            {inp.mode === 'paper' && ' Paper trading: orders move a simulated account only.'}
          </div>
        </div>
        <span style={{ marginLeft: 'auto', fontSize: 12, fontWeight: 700, padding: '3px 8px', borderRadius: 5,
          color: inp.broker_mode === 'live' ? 'var(--red)' : inp.broker_mode === 'paper' ? 'var(--blue)' : 'var(--yellow)',
          background: inp.broker_mode === 'live' ? 'rgba(255,77,106,0.12)' : inp.broker_mode === 'paper' ? 'rgba(77,143,255,0.12)' : 'rgba(255,201,64,0.12)' }}>
          {inp.broker_mode === 'live' ? 'LIVE TRADIER ACCOUNT' : inp.broker_mode === 'paper' ? 'PAPER TRADING' : 'TRADIER SANDBOX'}
        </span>
      </div>

      {inp.mode === 'paper' && acct?.scorecard && <PaperPanel acct={acct} orders={inp.paper_orders || []} onChange={load} />}

      <div style={box}>
        <H>Inputs</H>
        {inp.account_error
          ? <div style={{ color: 'var(--red)', fontSize: 13 }}>Could not read the broker account: {inp.account_error}</div>
          : (
            <div style={{ display: 'flex', gap: 22, flexWrap: 'wrap', fontSize: 13, marginBottom: 10 }}>
              <span>Settled cash <strong style={{ color: '#fff' }}>{usd(acct.settled_cash)}</strong></span>
              <span>10% budget <strong style={{ color: '#fff' }}>{usd(inp.budget)}</strong></span>
              <span>Portfolio value <strong style={{ color: '#fff' }}>{usd(acct.total_value)}</strong></span>
              <span>Holdings <strong style={{ color: '#fff' }}>{acct.holdings.length}</strong></span>
              <span style={{ color: 'var(--muted)', fontSize: 12 }}>{acct.settled_cash_note}</span>
            </div>
          )}
        <div style={{ fontSize: 12, color: 'var(--muted)', marginBottom: 6 }}>
          Researching {inp.candidates.length} candidates ({inp.rating_meaning?.candidates_considered}){inp.rating_meaning?.candidates_left_out?.length ? ` · not this run: ${inp.rating_meaning.candidates_left_out.join(', ')}` : ''} · labels from {inp.rating_meaning?.label_date || 'N/A'} · Top 50 list from {inp.rating_meaning?.top50_list_date || 'N/A'}
        </div>
        <div style={{ display: 'flex', flexWrap: 'wrap', gap: 6, marginBottom: 12 }}>
          {inp.candidates.length === 0 && <span style={{ fontSize: 13, color: 'var(--muted)' }}>No Strong Buy or Buy stocks right now.</span>}
          {inp.candidates.map(c => (
            <span key={c.symbol} title={c.rating_reason} style={{ fontSize: 12, padding: '3px 8px', borderRadius: 5,
              background: c.rating === 'Strong Buy' ? 'rgba(0,214,143,0.16)' : 'rgba(0,214,143,0.07)' }}>
              <strong style={{ color: '#fff' }}>{c.symbol}</strong> {c.rating} −{(c.drawdown * 100).toFixed(0)}%
            </span>
          ))}
        </div>
        <div style={{ display: 'flex', gap: 8, flexWrap: 'wrap', alignItems: 'center' }}>
          <select value={eng} onChange={e => setForm({ ...form, engine: e.target.value })} style={input} title="Rules: free, no AI. Claude: paid research with web search.">
            <option value="rules">Rules (free, no AI)</option>
            <option value="claude">Claude research (paid)</option>
          </select>
          <select value={form.horizon} onChange={e => setForm({ ...form, horizon: e.target.value })} style={input}>
            {['1–3 years', '3–5 years', '5–10 years'].map(h => <option key={h}>{h}</option>)}
          </select>
          <select value={form.risk} onChange={e => setForm({ ...form, risk: e.target.value })} style={input}>
            <option value="moderate">Moderate risk</option>
            <option value="aggressive">Aggressive risk</option>
          </select>
          <input value={form.restrictions} onChange={e => setForm({ ...form, restrictions: e.target.value })}
            placeholder="Restrictions (optional), e.g. no defense stocks" style={{ ...input, flex: 1, minWidth: 220 }} />
          <button className="ap-btn" onClick={start} disabled={running || (isClaude && !!inp.research_status) || !!inp.account_error}
            style={{ fontSize: 13, padding: '7px 14px' }}>
            {running ? `Researching… ${stage?.stage || ''}${stage?.turn ? ` (turn ${stage.turn})` : ''}` : '🔎 Research now'}
          </button>
        </div>
        <div style={{ fontSize: 12, color: 'var(--muted)', marginTop: 6 }}>
          {!isClaude ? 'Rules: buys the highest-ranked Strong Buy / Buy not already held, at 10% of settled cash; sells holdings labelled Sell. $0, no AI.'
            : inp.research_status ? `Research off: ${inp.research_status}` :
            `Uses ${inp.model} with capped web search, about $0.20–0.50 and 2–5 minutes per run · ${inp.runs_today}/${inp.max_runs_per_day} Claude runs today`}
          {inp.auto?.enabled && <div style={{ marginTop: 3 }}>
            Automatic paper run: {inp.auto.window_et}, {inp.engine === 'claude' ? 'Claude research' : 'rules'}, orders placed for you
            {inp.auto.ran_today ? ' · done today' : ' · not yet today'}.
          </div>}
        </div>
        {msg && <div style={{ fontSize: 13, color: 'var(--yellow)', marginTop: 6 }}>{msg}</div>}
      </div>

      {history.length > 0 && (
        <div style={{ display: 'flex', gap: 8, alignItems: 'center', marginBottom: 10 }}>
          <span style={{ fontSize: 12, color: 'var(--muted)' }}>Proposal</span>
          <select value={selected ?? ''} onChange={e => setSelected(Number(e.target.value))} style={input}>
            {history.map(h => (
              <option key={h.id} value={h.id}>
                {when(h.created_at)} · {h.status === 'ready' ? (h.decision === 'BUY' ? `BUY ${h.ticker}` : 'WAIT') : h.status}
              </option>
            ))}
          </select>
        </div>
      )}

      {current && <Proposal p={current} brokerMode={inp.broker_mode} />}
      <div style={{ fontSize: 12, color: 'var(--muted)', margin: '6px 2px' }}>{inp.disclaimer}</div>
    </div>
  )
}
