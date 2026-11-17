import { useCallback, useEffect, useMemo, useState } from 'react'

// Two separate $25,000 paper accounts, side by side. Data: GET /performance (api/performance.py).

const box = {
  background: 'var(--bg-card)', border: '1px solid var(--border)', borderRadius: 'var(--radius)',
  padding: '14px 16px', marginBottom: 14,
}
const th = { textAlign: 'left', padding: '6px 8px', color: 'var(--muted)', fontWeight: 600, fontSize: 11,
  textTransform: 'uppercase', letterSpacing: 0.4, whiteSpace: 'nowrap', borderBottom: '1px solid var(--border)' }
const td = { padding: '6px 8px', borderBottom: '1px solid rgba(255,255,255,0.04)', fontVariantNumeric: 'tabular-nums',
  fontSize: 13, whiteSpace: 'nowrap' }

// Validated categorical slots for the dark surface (dataviz palette, slots 1–3, all-pairs pass)
const SERIES = {
  autopilot: { name: 'AutoPilot', color: '#3987e5' },
  research: { name: 'Trade Research', color: '#d95926' },
  spy: { name: 'SPY (same period as Trade Research)', short: 'SPY', color: '#199e70', dash: '5 4' },
}

const num = v => v != null && Number.isFinite(Number(v))
const usd = v => !num(v) ? 'N/A'
  : `${Number(v) < 0 ? '-' : ''}$${Math.abs(Number(v)).toLocaleString(undefined, { minimumFractionDigits: 2, maximumFractionDigits: 2 })}`
const signedUsd = v => !num(v) ? 'N/A' : `${Number(v) > 0 ? '+' : ''}${usd(v)}`
const signedPct = (v, d = 2) => !num(v) ? 'N/A' : `${Number(v) > 0 ? '+' : ''}${Number(v).toFixed(d)}%`
const tone = v => !num(v) || Number(v) === 0 ? 'var(--text)' : Number(v) > 0 ? 'var(--green)' : 'var(--red)'
const shortDate = d => new Date(`${d}T12:00:00`).toLocaleDateString(undefined, { month: 'short', day: 'numeric' })

function Stat({ label, value, color, sub }) {
  return (
    <div style={{ minWidth: 110 }}>
      <div style={{ fontSize: 11, color: 'var(--muted)', textTransform: 'uppercase', letterSpacing: 0.4 }}>{label}</div>
      <div style={{ fontSize: 20, fontWeight: 700, color: color || '#fff', fontVariantNumeric: 'tabular-nums' }}>{value}</div>
      {sub && <div style={{ fontSize: 12, color: 'var(--muted)' }}>{sub}</div>}
    </div>
  )
}

function Swatch({ s }) {
  return (
    <svg width="18" height="10" aria-hidden="true" style={{ flex: 'none' }}>
      <line x1="1" y1="5" x2="17" y2="5" stroke={s.color} strokeWidth="2" strokeDasharray={s.dash} strokeLinecap="round" />
    </svg>
  )
}

function AutoPilotCard({ ap }) {
  if (ap?.error) return <div style={box}>AutoPilot: {ap.error}</div>
  const t = ap.totals
  const verdictColor = { meets_bar: 'var(--green)', below_bar: 'var(--red)' }[ap.verdict] || 'var(--yellow)'
  return (
    <div style={{ ...box, flex: '1 1 360px' }}>
      <div style={{ display: 'flex', alignItems: 'center', gap: 8, marginBottom: 4 }}>
        <Swatch s={SERIES.autopilot} /><span style={{ fontWeight: 700, color: '#fff' }}>AutoPilot</span>
        <span style={{ fontSize: 12, color: 'var(--muted)' }}>Daily Picks day trading · $25,000 paper</span>
      </div>
      <div style={{ fontSize: 12, color: 'var(--muted)', marginBottom: 12 }}>{ap.note}</div>
      <div style={{ display: 'flex', flexWrap: 'wrap', gap: '14px 22px', marginBottom: 12 }}>
        <Stat label="Value" value={usd(ap.start_cash + t.pnl)} />
        <Stat label="P&L" value={signedUsd(t.pnl)} color={tone(t.pnl)} sub={signedPct(t.return_pct)} />
        <Stat label="Max drawdown" value={usd(t.max_drawdown?.usd)} sub={signedPct(t.max_drawdown?.pct)} />
        <Stat label="Trades" value={t.trades} sub={`${t.wins} won · ${t.losses} lost · ${t.trading_days} days`} />
        <Stat label="Avg per trade" value={num(t.avg_r) ? `${t.avg_r > 0 ? '+' : ''}${t.avg_r.toFixed(2)}R` : 'N/A'}
              sub={num(t.avg_r_stderr) ? `±${t.avg_r_stderr.toFixed(2)}R luck band` : 'R = P&L ÷ $ risked'} />
      </div>
      {ap.verdict_detail && (
        <div style={{ fontSize: 13, borderLeft: `3px solid ${verdictColor}`, paddingLeft: 10 }}>
          <strong style={{ color: '#fff' }}>Go-live test: </strong>{ap.verdict_detail}
        </div>
      )}
    </div>
  )
}

function ResearchCard({ tr }) {
  if (tr?.error) return <div style={box}>Trade Research: {tr.error}</div>
  return (
    <div style={{ ...box, flex: '1 1 360px' }}>
      <div style={{ display: 'flex', alignItems: 'center', gap: 8, marginBottom: 4 }}>
        <Swatch s={SERIES.research} /><span style={{ fontWeight: 700, color: '#fff' }}>Trade Research</span>
        <span style={{ fontSize: 12, color: 'var(--muted)' }}>Top 50 buys, held · $25,000 paper</span>
      </div>
      <div style={{ fontSize: 12, color: 'var(--muted)', marginBottom: 12 }}>{tr.note}</div>
      {!tr.started ? <div style={{ fontSize: 13 }}>Not started yet.</div> : (() => {
        const t = tr.totals
        return (
          <>
            <div style={{ display: 'flex', flexWrap: 'wrap', gap: '14px 22px', marginBottom: 12 }}>
              <Stat label="Value" value={usd(t.value)} sub={`settled cash ${usd(t.settled_cash)}`} />
              <Stat label="P&L" value={signedUsd(t.pnl)} color={tone(t.pnl)} sub={signedPct(t.return_pct)} />
              <Stat label="vs SPY" value={num(t.vs_spy_pts) ? `${t.vs_spy_pts > 0 ? '+' : ''}${t.vs_spy_pts.toFixed(2)} pts` : 'N/A'}
                    color={tone(t.vs_spy_pts)} sub={`SPY ${signedPct(t.spy_return_pct)}`} />
              <Stat label="Max drawdown" value={usd(t.max_drawdown?.usd)} sub={signedPct(t.max_drawdown?.pct)} />
              <Stat label="Test" value={`Day ${t.day} of ${t.test_days}`} sub={`ends ${t.ends_on}`} />
            </div>
            <div style={{ fontSize: 13, color: 'var(--muted)' }}>
              {t.open_positions} open position{t.open_positions === 1 ? '' : 's'}
              {tr.holdings?.length ? `: ${tr.holdings.map(h => `${h.symbol} ×${h.quantity}`).join(', ')}` : ''}
              {' · '}{t.filled_buys} buy{t.filled_buys === 1 ? '' : 's'}, {t.filled_sells} sell{t.filled_sells === 1 ? '' : 's'} filled
            </div>
          </>
        )
      })()}
    </div>
  )
}

// ── Return-since-start chart: one % axis, ≤3 series, crosshair tooltip ──────

function buildSeries(data) {
  const out = []
  const ap = data.autopilot?.days || []
  if (ap.length) out.push({ key: 'autopilot', ...SERIES.autopilot,
    points: ap.map(d => ({ date: d.date, v: (d.value / data.autopilot.start_cash - 1) * 100, usd: d.value })) })
  const tr = data.trade_research?.started ? data.trade_research.days : []
  const lastPerDate = rows => Object.values(Object.fromEntries(rows.map(r => [r.date, r])))
  if (tr.length) {
    out.push({ key: 'research', ...SERIES.research,
      points: lastPerDate(tr).map(d => ({ date: d.date, v: d.return_pct, usd: d.value })) })
    const spy = lastPerDate(tr.filter(d => num(d.spy_return_pct)))
    if (spy.length) out.push({ key: 'spy', ...SERIES.spy, points: spy.map(d => ({ date: d.date, v: d.spy_return_pct })) })
  }
  return out
}

function ReturnChart({ data }) {
  const series = useMemo(() => buildSeries(data), [data])
  const [hover, setHover] = useState(null)
  const dates = useMemo(() => [...new Set(series.flatMap(s => s.points.map(p => p.date)))].sort(), [series])
  if (!dates.length) return <div style={{ color: 'var(--muted)', fontSize: 13 }}>No daily results yet.</div>

  const W = 760, H = 260, L = 52, R = 150, T = 14, B = 28
  const vals = series.flatMap(s => s.points.map(p => p.v)).concat(0)
  const rawLo = Math.min(...vals), rawHi = Math.max(...vals)
  // "nice" gridlines (…0.25, 0.5, 1, 2, 5…) so 0% always sits on one
  const span = Math.max(rawHi - rawLo, 0.5)
  const step = [0.1, 0.2, 0.25, 0.5, 1, 2, 2.5, 5, 10, 20, 25, 50, 100].find(s => span / s <= 5) || 100
  const lo = Math.floor(rawLo / step) * step, hi = Math.ceil(rawHi / step) * step
  const x = i => dates.length === 1 ? L + (W - L - R) / 2 : L + (i / (dates.length - 1)) * (W - L - R)
  const y = v => T + (1 - (v - lo) / (hi - lo)) * (H - T - B)
  const ticks = Array.from({ length: Math.round((hi - lo) / step) + 1 }, (_, k) => lo + k * step)
  const di = d => dates.indexOf(d)
  const labelEvery = Math.max(1, Math.ceil(dates.length / 8))

  // end labels, nudged apart so they never overlap
  const ends = series.map(s => { const p = s.points.at(-1); return { s, p, ly: y(p.v) } }).sort((a, b) => a.ly - b.ly)
  for (let k = 1; k < ends.length; k++) if (ends[k].ly - ends[k - 1].ly < 14) ends[k].ly = ends[k - 1].ly + 14

  const onMove = e => {
    const rect = e.currentTarget.getBoundingClientRect()
    const px = ((e.clientX - rect.left) / rect.width) * W
    let best = 0
    dates.forEach((_, i) => { if (Math.abs(x(i) - px) < Math.abs(x(best) - px)) best = i })
    setHover(best)
  }
  const hd = hover != null ? dates[hover] : null

  return (
    <div style={{ position: 'relative' }}>
      <svg viewBox={`0 0 ${W} ${H}`} width="100%" role="img" style={{ display: 'block', overflow: 'visible' }}
           aria-label="Return since start, percent, for AutoPilot, Trade Research and SPY"
           onMouseMove={onMove} onMouseLeave={() => setHover(null)}>
        {ticks.map((t, k) => (
          <g key={k}>
            <line x1={L} x2={W - R} y1={y(t)} y2={y(t)} stroke="rgba(255,255,255,0.06)" />
            <text x={L - 8} y={y(t) + 4} textAnchor="end" fontSize="11" fill="var(--muted)">{Math.abs(t) < 1e-9 ? '0' : t.toFixed(step < 0.25 ? 1 : step < 1 ? 2 : 0).replace(/\.?0+$/, '')}%</text>
          </g>
        ))}
        <line x1={L} x2={W - R} y1={y(0)} y2={y(0)} stroke="rgba(255,255,255,0.28)" />
        {dates.map((d, i) => (i % labelEvery === 0 || i === dates.length - 1) && (
          <text key={d} x={x(i)} y={H - 8} textAnchor="middle" fontSize="11" fill="var(--muted)">{shortDate(d)}</text>
        ))}
        {series.map(s => (
          <g key={s.key}>
            {s.points.length > 1 && (
              <polyline fill="none" stroke={s.color} strokeWidth="2" strokeDasharray={s.dash} strokeLinejoin="round"
                        strokeLinecap="round" points={s.points.map(p => `${x(di(p.date))},${y(p.v)}`).join(' ')} />
            )}
            {s.points.length === 1 && <circle cx={x(di(s.points[0].date))} cy={y(s.points[0].v)} r="4" fill={s.color} stroke="var(--bg-card)" strokeWidth="2" />}
          </g>
        ))}
        {ends.map(({ s, p, ly }) => (
          <text key={s.key} x={W - R + 8} y={ly + 4} fontSize="12" fill="var(--text)">
            {(s.short || s.name)} {signedPct(p.v, 1)}
          </text>
        ))}
        {hd && (
          <g>
            <line x1={x(hover)} x2={x(hover)} y1={T} y2={H - B} stroke="rgba(255,255,255,0.3)" />
            {series.map(s => {
              const p = s.points.find(q => q.date === hd)
              return p && <circle key={s.key} cx={x(hover)} cy={y(p.v)} r="4" fill={s.color} stroke="var(--bg-card)" strokeWidth="2" />
            })}
          </g>
        )}
      </svg>
      {hd && (
        <div style={{ position: 'absolute', top: 0, left: `${Math.min(x(hover) / W * 100, 62)}%`, marginLeft: 12,
                      background: 'var(--bg-form)', border: '1px solid var(--border)', borderRadius: 8, padding: '8px 10px',
                      fontSize: 12, pointerEvents: 'none', minWidth: 190, boxShadow: '0 4px 14px rgba(0,0,0,0.4)' }}>
          <div style={{ color: '#fff', fontWeight: 600, marginBottom: 4 }}>{shortDate(hd)}</div>
          {series.map(s => {
            const p = s.points.find(q => q.date === hd)
            return p && (
              <div key={s.key} style={{ display: 'flex', alignItems: 'center', gap: 6, lineHeight: 1.7 }}>
                <Swatch s={s} /><span style={{ color: 'var(--muted)' }}>{s.short || s.name}</span>
                <span style={{ marginLeft: 'auto', color: 'var(--text)', fontVariantNumeric: 'tabular-nums' }}>
                  {signedPct(p.v)}{num(p.usd) ? ` · ${usd(p.usd)}` : ''}
                </span>
              </div>
            )
          })}
        </div>
      )}
      <div style={{ display: 'flex', flexWrap: 'wrap', gap: 16, marginTop: 8, fontSize: 12, color: 'var(--muted)' }}>
        {series.map(s => <span key={s.key} style={{ display: 'flex', alignItems: 'center', gap: 6 }}><Swatch s={s} />{s.name}</span>)}
      </div>
    </div>
  )
}

function DailyTables({ data }) {
  const ap = [...(data.autopilot?.days || [])].reverse()
  const tr = data.trade_research?.started ? [...data.trade_research.days].reverse() : []
  return (
    <div style={{ display: 'flex', flexWrap: 'wrap', gap: 14 }}>
      <div style={{ flex: '1 1 360px', overflowX: 'auto' }}>
        <div style={{ fontWeight: 600, color: '#fff', margin: '4px 0 6px' }}>AutoPilot by day</div>
        <table style={{ width: '100%', borderCollapse: 'collapse' }}>
          <thead><tr>{['Date', 'Trades', 'W / L', 'P&L', 'R', 'Value'].map(h => <th key={h} style={th}>{h}</th>)}</tr></thead>
          <tbody>
            {ap.map(d => (
              <tr key={d.date}>
                <td style={td}>{d.date}</td><td style={td}>{d.trades}</td><td style={td}>{d.wins} / {d.losses}</td>
                <td style={{ ...td, color: tone(d.pnl) }}>{signedUsd(d.pnl)}</td>
                <td style={td}>{num(d.total_r) ? d.total_r.toFixed(2) : 'N/A'}</td><td style={td}>{usd(d.value)}</td>
              </tr>
            ))}
            {!ap.length && <tr><td style={td} colSpan={6}>No days yet.</td></tr>}
          </tbody>
        </table>
      </div>
      <div style={{ flex: '1 1 360px', overflowX: 'auto' }}>
        <div style={{ fontWeight: 600, color: '#fff', margin: '4px 0 6px' }}>Trade Research by day</div>
        <table style={{ width: '100%', borderCollapse: 'collapse' }}>
          <thead><tr>{['Date', 'Value', 'Return', 'SPY', 'vs SPY'].map(h => <th key={h} style={th}>{h}</th>)}</tr></thead>
          <tbody>
            {tr.map((d, i) => {
              const ex = num(d.spy_return_pct) ? d.return_pct - d.spy_return_pct : null
              return (
                <tr key={`${d.date}-${i}`}>
                  <td style={td}>{d.date}{d.live ? ' (now)' : i === tr.length - 1 ? ' (start)' : ''}</td>
                  <td style={td}>{usd(d.value)}</td>
                  <td style={{ ...td, color: tone(d.return_pct) }}>{signedPct(d.return_pct)}</td>
                  <td style={td}>{signedPct(d.spy_return_pct)}</td>
                  <td style={{ ...td, color: tone(ex) }}>{num(ex) ? `${ex > 0 ? '+' : ''}${ex.toFixed(2)} pts` : 'N/A'}</td>
                </tr>
              )
            })}
            {!tr.length && <tr><td style={td} colSpan={5}>Not started yet.</td></tr>}
          </tbody>
        </table>
      </div>
    </div>
  )
}

export default function Performance() {
  const [data, setData] = useState(null)
  const [err, setErr] = useState(null)
  const load = useCallback(async () => {
    try {
      const res = await fetch('/performance')
      if (!res.ok) throw new Error(`HTTP ${res.status}`)
      setData(await res.json()); setErr(null)
    } catch (e) { setErr(String(e.message || e)) }
  }, [])
  useEffect(() => { load(); const t = setInterval(load, 60_000); return () => clearInterval(t) }, [load])

  if (err && !data) return <div style={box}>Could not load performance: {err}</div>
  if (!data) return <div style={{ color: 'var(--muted)' }}>Loading performance…</div>
  const ai = data.ai_cost || {}
  return (
    <div>
      <div style={{ display: 'flex', alignItems: 'baseline', gap: 12, marginBottom: 12, flexWrap: 'wrap' }}>
        <h2 style={{ margin: 0, color: '#fff', fontSize: 20 }}>Performance</h2>
        <span style={{ fontSize: 13, color: 'var(--muted)' }}>
          Two separate $25,000 paper accounts. No real money. Updated {new Date(data.generated_at).toLocaleTimeString()}.
        </span>
      </div>
      <div style={{ display: 'flex', flexWrap: 'wrap', gap: 14 }}>
        <AutoPilotCard ap={data.autopilot} />
        <ResearchCard tr={data.trade_research} />
      </div>
      <div style={box}>
        <div style={{ fontWeight: 700, color: '#fff', marginBottom: 10 }}>Return since each account started</div>
        <ReturnChart data={data} />
      </div>
      {!ai.error && (
        <div style={{ ...box, fontSize: 13 }}>
          <strong style={{ color: '#fff' }}>Claude spend (estimated): {usd(ai.total_usd)}</strong>
          <span style={{ color: 'var(--muted)' }}> · Trade Research {usd(ai.trade_research_usd)} over {ai.trade_research_runs} run{ai.trade_research_runs === 1 ? '' : 's'}
            {' · '}Top 50 {usd(ai.top50_usd)}. Compare with the P&L above: paper gains that don't cover this aren't gains.</span>
        </div>
      )}
      <div style={box}><DailyTables data={data} /></div>
    </div>
  )
}
