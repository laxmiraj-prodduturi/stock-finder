import { useCallback, useEffect, useMemo, useRef, useState } from 'react'
import { Badge, Banner, Card, Empty, Loading, PageHeader, Stat, num, pct } from '../ui/kit'

// Backtest reports from research/*_backtest.py (uploaded with the shared token).
// Data: GET /backtest/reports and /backtest/reports/{id} (api/backtest.py).

// Validated categorical slots on the dark card surface (dataviz validator, all checks pass).
const C = { live: '#3987e5', wf: '#d95926', spy: '#199e70' }

const ratio = v => num(v) ? Number(v).toFixed(2) : '–'

function LineChart({ series, height = 260, label }) {
  const wrap = useRef(null)
  const [w, setW] = useState(800)
  const [hover, setHover] = useState(null)
  useEffect(() => {
    if (!wrap.current) return undefined
    const ro = new ResizeObserver(([e]) => setW(Math.max(320, e.contentRect.width)))
    ro.observe(wrap.current)
    return () => ro.disconnect()
  }, [])
  const pad = { l: 52, r: 96, t: 12, b: 28 }
  const dates = series[0]?.points.map(p => p[0]) || []
  const all = series.flatMap(s => s.points.map(p => p[1]))
  if (!dates.length) return <Empty title="No data" />
  const lo = Math.min(...all, 1), hi = Math.max(...all, 1)
  const span = hi - lo || 1
  const yMin = lo - span * 0.05, yMax = hi + span * 0.05
  const iw = w - pad.l - pad.r, ih = height - pad.t - pad.b
  const x = i => pad.l + (dates.length === 1 ? 0 : (i / (dates.length - 1)) * iw)
  const y = v => pad.t + (1 - (v - yMin) / (yMax - yMin)) * ih
  const ticks = Array.from({ length: 5 }, (_, k) => yMin + ((yMax - yMin) * k) / 4)
  const years = []
  dates.forEach((d, i) => { if (i === 0 || d.slice(0, 4) !== dates[i - 1].slice(0, 4)) years.push([d.slice(0, 4), i]) })
  const step = Math.max(1, Math.ceil(years.length / Math.max(2, Math.floor(iw / 70))))
  const path = pts => pts.map((p, i) => `${i ? 'L' : 'M'}${x(i).toFixed(1)},${y(p[1]).toFixed(1)}`).join('')
  const onMove = e => {
    const r = e.currentTarget.getBoundingClientRect()
    const i = Math.round(((e.clientX - r.left - pad.l) / iw) * (dates.length - 1))
    setHover(i >= 0 && i < dates.length ? i : null)
  }
  // direct labels at the right end, nudged apart so they never overlap
  const ends = series.map(s => ({ s, v: s.points[s.points.length - 1][1] })).sort((a, b) => y(a.v) - y(b.v))
  let last = -Infinity
  ends.forEach(e => { e.ly = Math.max(y(e.v), last + 16); last = e.ly })

  return (
    <div ref={wrap} style={{ position: 'relative' }}>
      <svg width={w} height={height} role="img" aria-label={label} onMouseMove={onMove} onMouseLeave={() => setHover(null)}
           style={{ display: 'block', overflow: 'visible' }}>
        {ticks.map((t, k) => (
          <g key={k}>
            <line x1={pad.l} x2={pad.l + iw} y1={y(t)} y2={y(t)} stroke="var(--border)" strokeWidth="1" />
            <text x={pad.l - 8} y={y(t) + 4} textAnchor="end" fontSize="11" fill="var(--muted)">{`$${t.toFixed(2)}`}</text>
          </g>
        ))}
        <line x1={pad.l} x2={pad.l + iw} y1={y(1)} y2={y(1)} stroke="var(--border-strong)" strokeWidth="1" strokeDasharray="2 3" />
        {years.filter((_, k) => k % step === 0).map(([yr, i]) => (
          <text key={yr} x={x(i)} y={height - 8} fontSize="11" fill="var(--muted)" textAnchor="middle">{yr}</text>
        ))}
        {series.map(s => (
          <path key={s.name} d={path(s.points)} fill="none" stroke={s.color} strokeWidth="2" strokeDasharray={s.dash}
                strokeLinejoin="round" strokeLinecap="round" />
        ))}
        {ends.map(({ s, v, ly }) => (
          <text key={s.name} x={pad.l + iw + 8} y={ly + 4} fontSize="12" fill="var(--text)">
            {s.short || s.name} ${v.toFixed(2)}
          </text>
        ))}
        {hover != null && (
          <g>
            <line x1={x(hover)} x2={x(hover)} y1={pad.t} y2={pad.t + ih} stroke="var(--muted)" strokeWidth="1" />
            {series.map(s => s.points[hover] && (
              <circle key={s.name} cx={x(hover)} cy={y(s.points[hover][1])} r="4.5" fill={s.color} stroke="var(--bg-card)" strokeWidth="2" />
            ))}
          </g>
        )}
      </svg>
      {hover != null && (
        <div style={{ position: 'absolute', top: 4, left: Math.min(Math.max(x(hover) + 12, 0), w - 200), pointerEvents: 'none',
                      background: 'var(--bg-side)', border: '1px solid var(--border-strong)', borderRadius: 8, padding: '8px 10px',
                      fontSize: 12, fontVariantNumeric: 'tabular-nums', minWidth: 170 }}>
          <div className="k-muted" style={{ marginBottom: 4 }}>Week of {dates[hover]}</div>
          {series.map(s => s.points[hover] && (
            <div key={s.name} style={{ display: 'flex', alignItems: 'center', gap: 8 }}>
              <Swatch s={s} /><span>{s.short || s.name}</span>
              <span style={{ marginLeft: 'auto', color: 'var(--text-strong)' }}>${s.points[hover][1].toFixed(2)}</span>
            </div>
          ))}
        </div>
      )}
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

function Legend({ series }) {
  return (
    <div style={{ display: 'flex', gap: 16, flexWrap: 'wrap', fontSize: 13 }}>
      {series.map(s => <span key={s.name} style={{ display: 'inline-flex', alignItems: 'center', gap: 6 }}><Swatch s={s} />{s.name}</span>)}
    </div>
  )
}

function rebase(points, fromDate) {
  const sub = points.filter(p => p[0] >= fromDate)
  if (!sub.length) return []
  const i = points.findIndex(p => p[0] >= fromDate)
  const base = i > 0 ? points[i - 1][1] : 1
  return sub.map(p => [p[0], p[1] / base])
}

function Report({ rep }) {
  const res = rep.results || {}
  const live = res.live || {}, spy = res.spy || {}, wf = res.walk_forward || {}, rnd = res.random || {}
  const lm = live.metrics || {}, sm = spy.metrics || {}, wm = wf.metrics || {}, wsm = wf.spy_metrics || {}
  const tr = live.trades || {}
  const wfStart = wf.curve?.[0]?.[0]
  const s1 = [
    { name: 'Live settings (after costs)', short: 'Live', color: C.live, points: live.curve || [] },
    { name: 'SPY held the same weeks', short: 'SPY', color: C.spy, dash: '6 4', points: spy.curve || [] },
  ]
  const s2 = wfStart ? [
    { name: 'Walk-forward: tuned on 3 years, tested on the next', short: 'Walk-fwd', color: C.wf, points: wf.curve || [] },
    { name: 'SPY, same weeks', short: 'SPY', color: C.spy, dash: '6 4', points: rebase(spy.curve || [], wfStart) },
  ] : null
  const years = Object.keys(live.yearly || {}).sort()
  const pass = rep.verdict === 'pass'

  return (
    <>
      <Banner kind={pass ? 'info' : 'warn'} title={pass ? 'Passes every check.' : 'Not proven.'}>
        {pass ? 'The rules beat SPY and random picks, and the result survives the correction for variants tried.'
              : 'The rules do not clear every validation check, so this result is not evidence of an edge.'}
      </Banner>

      <Card title="Validation checks">
        <ul className="k-list">
          {(rep.checks || []).map(c => (
            <li key={c.test}>
              <span style={{ flex: '0 0 auto' }}><Badge kind={c.pass ? 'good' : 'bad'}>{c.pass ? '✓ Pass' : '✗ Fail'}</Badge></span>
              <span>{c.test} <span className="k-muted">· {c.detail}</span></span>
            </li>
          ))}
        </ul>
      </Card>

      <section className="k-grid k-grid--4" aria-label="Key numbers">
        <div className="k-tile"><Stat label="Yearly return (CAGR)" value={pct(lm.cagr_pct)} tone={lm.cagr_pct > sm.cagr_pct ? 'up' : 'down'} sub={`SPY ${pct(sm.cagr_pct)}`} /></div>
        <div className="k-tile"><Stat label="Sharpe ratio" value={ratio(lm.sharpe)} sub={`SPY ${ratio(sm.sharpe)} · random median ${ratio(rnd.sharpe_median)}`} /></div>
        <div className="k-tile"><Stat label="Worst drawdown" value={pct(lm.max_drawdown_pct)} sub={`SPY ${pct(sm.max_drawdown_pct)}`} /></div>
        <div className="k-tile"><Stat label="Trades" value={tr.filled ?? '–'} sub={`${tr.win_rate_pct ?? '–'}% won · ${num(tr.avg_r) ? `${tr.avg_r > 0 ? '+' : ''}${tr.avg_r.toFixed(2)}R` : '–'} per trade`} /></div>
      </section>

      <Card title="Growth of $1: live settings vs SPY" aside={`${rep.period?.start} to ${rep.period?.end} · ${rep.period?.stand_down_weeks} stand-down weeks in cash`}>
        <Legend series={s1} />
        <LineChart series={s1} label="Growth of one dollar, live settings versus SPY" />
      </Card>

      {s2 && (
        <Card title="Walk-forward test (unseen years only)"
              aside={`Sharpe ${ratio(wm.sharpe)} vs SPY ${ratio(wsm.sharpe)} · deflated Sharpe ${wf.dsr ?? '–'} after ${wf.n_trials} variants`}>
          <Legend series={s2} />
          <LineChart series={s2} height={220} label="Growth of one dollar, walk-forward test versus SPY" />
        </Card>
      )}

      <div className="k-row">
        <Card className="k-main" title="Year by year">
          <div className="k-table-wrap">
            <table className="k-table">
              <thead><tr><th>Year</th><th className="k-num">Live settings</th><th className="k-num">Walk-forward</th><th className="k-num">SPY</th></tr></thead>
              <tbody>
                {years.map(y => (
                  <tr key={y}>
                    <td>{y}</td>
                    <td className={`k-num ${live.yearly[y] > (spy.yearly || {})[y] ? 'k-up' : ''}`}>{pct(live.yearly[y])}</td>
                    <td className="k-num">{pct((wf.yearly || {})[y])}</td>
                    <td className="k-num">{pct((spy.yearly || {})[y])}</td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        </Card>
        <Card className="k-aside" title="Settings chosen each walk-forward year">
          <div className="k-table-wrap">
            <table className="k-table">
              <thead><tr><th>Test year</th><th>Stop</th><th>Target</th><th>Entry</th><th>Picks</th><th className="k-num">Result</th></tr></thead>
              <tbody>
                {(wf.chosen || []).map(c => (
                  <tr key={c.test_year}>
                    <td>{c.test_year}</td><td>{c.params.stop_atr} ATR</td><td>{c.params.target_r}R</td>
                    <td>+{c.params.entry_atr} ATR</td><td>{c.params.max_picks}</td>
                    <td className="k-num">{pct(c.test_return_pct)}</td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        </Card>
      </div>

      <Card title="Data, costs and limits">
        <div className="k-kv"><span>Prices</span><span>{rep.data?.prices}</span></div>
        <div className="k-kv"><span>Universe</span><span>{rep.data?.universe}</span></div>
        <div className="k-kv"><span>Price coverage of members</span><span>{rep.data?.coverage?.pct}%</span></div>
        <div className="k-kv"><span>Trading costs</span><span>{rep.costs?.text}</span></div>
        <div className="k-kv"><span>Live settings</span>
          <span>stop {rep.live_params?.stop_atr} ATR, target {rep.live_params?.target_r}R, entry +{rep.live_params?.entry_atr} ATR, {rep.live_params?.max_picks} picks</span></div>
        <ul style={{ margin: '4px 0 0', paddingLeft: 18, color: 'var(--muted)', fontSize: 13 }}>
          {(rep.caveats || []).map(c => <li key={c}>{c}</li>)}
        </ul>
      </Card>
    </>
  )
}

export default function Backtests() {
  const [list, setList] = useState(null)
  const [sel, setSel] = useState(null)
  const [rep, setRep] = useState(null)
  const [err, setErr] = useState(null)
  const load = useCallback(async () => {
    try {
      const r = await fetch('/backtest/reports')
      if (!r.ok) throw new Error(`HTTP ${r.status}`)
      const d = await r.json()
      setList(d.reports)
      setSel(s => s ?? d.reports[0]?.id ?? null)
    } catch (e) { setErr(String(e.message || e)) }
  }, [])
  useEffect(() => { load() }, [load])
  useEffect(() => {
    if (sel == null) return
    setRep(null)
    fetch(`/backtest/reports/${sel}`).then(r => r.json()).then(setRep).catch(e => setErr(String(e)))
  }, [sel])

  const latestByStrategy = useMemo(() => {
    const seen = new Set()
    return (list || []).filter(r => (seen.has(r.strategy) ? false : (seen.add(r.strategy), true)))
  }, [list])

  if (err && !list) return <Banner kind="bad" title="Could not load backtests.">{err}</Banner>
  if (!list) return <Loading label="Loading backtests…" />
  return (
    <>
      <PageHeader crumb="Research / Backtests" title="Backtests"
                  subtitle="Each strategy's rules tested on 2017–2026 history with trading costs, out-of-sample years and a correction for variants tried"
                  actions={latestByStrategy.length > 1 && (
                    <label className="k-muted" style={{ fontSize: 13 }}>Report{' '}
                      <select value={sel ?? ''} onChange={e => setSel(Number(e.target.value))}
                              style={{ background: 'var(--bg-card)', color: 'var(--text)', border: '1px solid var(--border-strong)', borderRadius: 6, padding: '4px 8px' }}>
                        {list.map(r => <option key={r.id} value={r.id}>{r.title} · {r.created.slice(0, 10)}</option>)}
                      </select>
                    </label>
                  )} />
      {!list.length ? <Empty title="No backtests yet">Run <code>python -m research.weekly_rules_backtest</code> on the laptop; the report uploads here.</Empty>
        : rep ? <Report rep={rep} /> : <Loading label="Loading report…" />}
    </>
  )
}
