import React, { useCallback, useEffect, useState } from 'react'

// Weekly swing picks researched by a local open-source model (research machine) and paper traded
// in their own $25,000 account (trading server). Data: GET /weekly/overview (api/weekly/router.py).

const box = {
  background: 'var(--bg-card)', border: '1px solid var(--border)', borderRadius: 'var(--radius)',
  padding: '14px 16px', marginBottom: 14,
}
const th = { textAlign: 'left', padding: '6px 8px', color: 'var(--muted)', fontWeight: 600, fontSize: 11,
  textTransform: 'uppercase', letterSpacing: 0.4, whiteSpace: 'nowrap', borderBottom: '1px solid var(--border)' }
const td = { padding: '6px 8px', borderBottom: '1px solid rgba(255,255,255,0.04)', fontVariantNumeric: 'tabular-nums',
  fontSize: 13, whiteSpace: 'nowrap' }
const muted = { fontSize: 12, color: 'var(--muted)' }

const num = v => v != null && Number.isFinite(Number(v))
const usd = v => !num(v) ? 'N/A'
  : `${Number(v) < 0 ? '-' : ''}$${Math.abs(Number(v)).toLocaleString(undefined, { minimumFractionDigits: 2, maximumFractionDigits: 2 })}`
const signedUsd = v => !num(v) ? 'N/A' : `${Number(v) > 0 ? '+' : ''}${usd(v)}`
const signedPct = v => !num(v) ? 'N/A' : `${Number(v) > 0 ? '+' : ''}${Number(v).toFixed(2)}%`
const tone = v => !num(v) || Number(v) === 0 ? 'var(--text)' : Number(v) > 0 ? 'var(--green)' : 'var(--red)'
const label = s => (s || '').replace(/_/g, ' ')
const day = d => d ? new Date(`${d}T12:00:00`).toLocaleDateString(undefined, { weekday: 'short', month: 'short', day: 'numeric' }) : 'N/A'

function Stat({ label: l, value, color, sub }) {
  return (
    <div style={{ minWidth: 110 }}>
      <div style={{ fontSize: 11, color: 'var(--muted)', textTransform: 'uppercase', letterSpacing: 0.4 }}>{l}</div>
      <div style={{ fontSize: 20, fontWeight: 700, color: color || '#fff', fontVariantNumeric: 'tabular-nums' }}>{value}</div>
      {sub && <div style={muted}>{sub}</div>}
    </div>
  )
}

function PickCard({ p }) {
  const newsTone = { positive: 'var(--green)', negative: 'var(--red)' }[p.news_read] || 'var(--muted)'
  return (
    <div style={{ ...box, flex: '1 1 320px', marginBottom: 0 }}>
      <div style={{ display: 'flex', alignItems: 'baseline', gap: 8, flexWrap: 'wrap' }}>
        <span style={{ ...muted, fontWeight: 700 }}>#{p.rank}</span>
        <span style={{ fontSize: 18, fontWeight: 700, color: '#fff' }}>{p.symbol}</span>
        <span style={muted}>{p.name}{p.theme ? ` · ${p.theme}` : ''}</span>
      </div>
      <div style={{ fontSize: 13, margin: '6px 0 10px' }}>{p.why}</div>
      <div style={{ display: 'flex', gap: 18, flexWrap: 'wrap', marginBottom: 10 }}>
        <Stat label="Buy limit" value={usd(p.entry_limit)} sub={`close ${usd(p.close)}`} />
        <Stat label="Stop" value={usd(p.stop)} color="var(--red)" sub={`${p.atr ? ((p.entry_limit - p.stop) / p.atr).toFixed(1) : '?'} ATR`} />
        <Stat label="Target" value={usd(p.target)} color="var(--green)" sub={`${p.reward_risk}R`} />
        {num(p.example_shares) && <Stat label="Size ($25k)" value={`${p.example_shares} sh`} sub={usd(p.example_cost)} />}
      </div>
      <div style={{ ...muted, marginBottom: 6 }}>
        {label(p.setup)} · conviction {p.conviction}/10 · news <span style={{ color: newsTone }}>{p.news_read}</span>
      </div>
      {!!p.thesis?.length && <ul style={{ margin: '4px 0', paddingLeft: 18, fontSize: 13 }}>{p.thesis.map((t, i) => <li key={i}>{t}</li>)}</ul>}
      {!!p.risks?.length && (
        <div style={{ fontSize: 13, marginTop: 6 }}><strong style={{ color: 'var(--red)' }}>Risks: </strong>{p.risks.join(' · ')}</div>
      )}
      {!!p.news?.length && (
        <details style={{ marginTop: 8, fontSize: 12 }}>
          <summary style={{ cursor: 'pointer', color: 'var(--muted)' }}>{p.news.length} headlines the model read</summary>
          {p.news.map((n, i) => (
            <div key={i} style={{ marginTop: 4 }}>
              <span style={{ color: 'var(--muted)' }}>{(n.published || '').slice(0, 10)} </span>
              {n.url ? <a href={n.url} target="_blank" rel="noreferrer">{n.title}</a> : n.title}
            </div>
          ))}
        </details>
      )}
    </div>
  )
}

function Research({ run }) {
  if (!run) return <div style={box}>No weekly picks yet.</div>
  const m = run.market || {}
  const u = run.usage || {}
  return (
    <>
      <div style={box}>
        <div style={{ display: 'flex', gap: 12, alignItems: 'baseline', flexWrap: 'wrap' }}>
          <strong style={{ color: '#fff' }}>Week of {day(run.week_of)}</strong>
          <span style={muted}>
            {run.model} · {run.source === 'local' ? 'researched here' : `from ${run.source.replace('import:', '')}`}
            {' · '}{new Date(run.created_at).toLocaleString()}{num(u.minutes) ? ` · ${u.minutes} min` : ''}
          </span>
        </div>
        {m.note && <div style={{ fontSize: 13, marginTop: 8 }}>{m.note}</div>}
        <div style={{ ...muted, marginTop: 6 }}>
          SPY {m.spy?.close} ({m.spy_trend}) · VIX {m.vix ?? 'N/A'} · Top 50 list of {m.top50_date || 'N/A'}
          {m.week?.first && <> · buy orders valid until {day(m.week.entry_deadline)}, time exit {day(m.week.last)} 15:50 ET</>}
        </div>
        {m.earnings_gap && <div style={{ ...muted, color: 'var(--yellow)' }}>{m.earnings_gap}</div>}
      </div>
      <div style={{ display: 'flex', flexWrap: 'wrap', gap: 14, marginBottom: 14 }}>
        {run.picks.map(p => <PickCard key={p.symbol} p={p} />)}
        {!run.picks.length && <div style={{ ...box, flex: 1, marginBottom: 0 }}>No picks this week: nothing passed the review{m.notes?.length ? ` (${m.notes.join('; ')})` : ''}.</div>}
      </div>
      <Considered run={run} />
    </>
  )
}

function Considered({ run }) {
  const m = run.market || {}
  const c = run.candidates || []
  if (!c.length && !m.excluded?.length) return null
  return (
    <details style={box}>
      <summary style={{ cursor: 'pointer', fontWeight: 600, color: '#fff' }}>
        All {c.length} reviewed stocks{m.excluded?.length ? `, ${m.excluded.length} excluded` : ''}
      </summary>
      <div style={{ overflowX: 'auto', marginTop: 8 }}>
        <table style={{ width: '100%', borderCollapse: 'collapse' }}>
          <thead><tr>{['Stock', 'Score', 'Verdict', 'Setup', 'Conv.', '1w', '3m', 'RSI', 'Notes'].map(h => <th key={h} style={th}>{h}</th>)}</tr></thead>
          <tbody>
            {c.map(x => {
              const r = x.review || {}
              return (
                <tr key={x.symbol}>
                  <td style={td}><strong>{x.symbol}</strong></td><td style={td}>{x.tech_score}</td>
                  <td style={{ ...td, color: r.verdict === 'candidate' ? 'var(--green)' : 'var(--muted)' }}>{r.verdict || 'N/A'}</td>
                  <td style={td}>{label(r.setup)}</td><td style={td}>{r.conviction ?? ''}</td>
                  <td style={{ ...td, color: tone(x.tech?.ret_1w) }}>{signedPct(x.tech?.ret_1w)}</td>
                  <td style={{ ...td, color: tone(x.tech?.ret_3m) }}>{signedPct(x.tech?.ret_3m)}</td>
                  <td style={td}>{x.tech?.rsi14}</td>
                  <td style={{ ...td, whiteSpace: 'normal', minWidth: 240 }}>{(r.thesis || [])[0] || r.notes}</td>
                </tr>
              )
            })}
          </tbody>
        </table>
      </div>
      {!!m.excluded?.length && (
        <div style={{ ...muted, marginTop: 8 }}>Excluded: {m.excluded.map(e => `${e.symbol} (${e.why})`).join(' · ')}</div>
      )}
      {!!m.not_reviewed?.length && <div style={{ ...muted, marginTop: 4 }}>Lower numbers score, not sent to the model: {m.not_reviewed.join(', ')}</div>}
    </details>
  )
}

const LIST_NAMES = { local: 'Local model', claude: 'Claude', numbers: 'Numbers only' }

function Compare({ c }) {
  if (!c || !c.weeks?.length) return null
  const srcs = ['local', 'claude', 'numbers']
  const cell = (l) => {
    if (!l) return <td style={td}>N/A</td>
    if (l.status !== 'ready') return <td style={{ ...td, color: 'var(--muted)' }} title={l.detail?.why || l.error || ''}>{l.status}</td>
    const sc = l.score
    const syms = l.picks.map(p => p.symbol).join(', ') || 'no picks'
    if (!sc) return <td style={{ ...td, whiteSpace: 'normal' }}>{syms}<div style={muted}>not scored yet</div></td>
    return (
      <td style={{ ...td, whiteSpace: 'normal', minWidth: 150 }}>
        <span style={{ color: tone(sc.return_per_pick_pct), fontWeight: 600 }}>{signedPct(sc.return_per_pick_pct)}</span>
        <span style={muted}> · {sc.filled}/{sc.picks} filled{num(sc.avg_r) ? ` · ${sc.avg_r > 0 ? '+' : ''}${sc.avg_r.toFixed(2)}R` : ''}{sc.final ? '' : ' · in progress'}</span>
        <div style={muted}>{syms}</div>
      </td>
    )
  }
  return (
    <div style={box}>
      <div style={{ fontWeight: 700, color: '#fff', marginBottom: 4 }}>Local model vs Claude vs no AI</div>
      <div style={{ ...muted, marginBottom: 10 }}>
        Same 15 stocks, same facts, same rules: buy at the limit by Tuesday, stop, target or Friday exit, from daily prices.
        Unfilled picks count as 0%. {c.claude_model ? `Claude: ${c.claude_model}.` : ''} It takes 8–12 weeks of picks before a difference means much.
      </div>
      <div style={{ display: 'flex', flexWrap: 'wrap', gap: '14px 22px', marginBottom: 12 }}>
        {srcs.map(s => {
          const t = c.totals[s] || {}
          return <Stat key={s} label={LIST_NAMES[s]} value={signedPct(t.sum_return_pct)} color={tone(t.sum_return_pct)}
                       sub={`${t.weeks || 0} weeks · ${t.trades || 0} trades${num(t.avg_r) ? ` · ${t.avg_r > 0 ? '+' : ''}${t.avg_r.toFixed(2)}R` : ''}`} />
        })}
      </div>
      <div style={{ overflowX: 'auto' }}>
        <table style={{ width: '100%', borderCollapse: 'collapse' }}>
          <thead><tr>{['Week', 'Local model', 'Claude', 'Numbers only', 'SPY'].map(h => <th key={h} style={th}>{h}</th>)}</tr></thead>
          <tbody>
            {c.weeks.map(w => (
              <tr key={w.week_of}>
                <td style={td}>{w.week_of}</td>
                {srcs.map(s => <React.Fragment key={s}>{cell(w.lists[s])}</React.Fragment>)}
                <td style={{ ...td, color: tone(w.spy_pct) }}>{signedPct(w.spy_pct)}</td>
              </tr>
            ))}
          </tbody>
        </table>
      </div>
    </div>
  )
}

function Paper({ p }) {
  if (!p) return null
  const statusColor = { open: 'var(--yellow)', closed: 'var(--text)', expired: 'var(--muted)', cancelled: 'var(--muted)' }
  return (
    <div style={box}>
      <div style={{ fontWeight: 700, color: '#fff', marginBottom: 10 }}>Weekly Picks paper account · {usd(p.start_cash)} start</div>
      <div style={{ display: 'flex', flexWrap: 'wrap', gap: '14px 22px', marginBottom: 12 }}>
        <Stat label="Value" value={usd(p.value)} sub={signedPct(p.return_pct)} />
        <Stat label="Realized" value={signedUsd(p.realized)} color={tone(p.realized)} />
        <Stat label="Open P&L" value={signedUsd(p.unrealized)} color={tone(p.unrealized)} />
        <Stat label="Closed trades" value={p.closed} sub={`${p.wins} won`} />
        <Stat label="Avg per trade" value={num(p.avg_r) ? `${p.avg_r > 0 ? '+' : ''}${p.avg_r.toFixed(2)}R` : 'N/A'} />
      </div>
      <div style={{ overflowX: 'auto' }}>
        <table style={{ width: '100%', borderCollapse: 'collapse' }}>
          <thead><tr>{['Week', 'Stock', 'Shares', 'Limit', 'Stop', 'Target', 'Status', 'Fill', 'Exit', 'P&L'].map(h => <th key={h} style={th}>{h}</th>)}</tr></thead>
          <tbody>
            {p.trades.map(t => (
              <tr key={t.id}>
                <td style={td}>{t.week_of}</td><td style={td}><strong>{t.symbol}</strong></td><td style={td}>{t.shares}</td>
                <td style={td}>{usd(t.entry_limit)}</td><td style={td}>{usd(t.stop)}</td><td style={td}>{usd(t.target)}</td>
                <td style={{ ...td, color: statusColor[t.status] }} title={t.note || ''}>{t.status}{t.exit_reason ? ` (${label(t.exit_reason)})` : ''}</td>
                <td style={td}>{usd(t.fill_price)}</td>
                <td style={td}>{t.status === 'open' ? `now ${usd(t.price)}` : usd(t.exit_price)}</td>
                <td style={{ ...td, color: tone(t.pnl ?? t.unrealized) }}>{signedUsd(t.pnl ?? t.unrealized)}</td>
              </tr>
            ))}
            {!p.trades.length && <tr><td style={td} colSpan={10}>No trades yet. Picks arrive from the research machine each weekend.</td></tr>}
          </tbody>
        </table>
      </div>
    </div>
  )
}

export default function WeeklyPicks() {
  const [data, setData] = useState(null)
  const [err, setErr] = useState(null)
  const [busy, setBusy] = useState(false)
  const load = useCallback(async () => {
    try {
      const res = await fetch('/weekly/overview')
      if (!res.ok) throw new Error(`HTTP ${res.status}`)
      setData(await res.json()); setErr(null)
    } catch (e) { setErr(String(e.message || e)) }
  }, [])
  const running = data?.progress?.running
  useEffect(() => { load(); const t = setInterval(load, running ? 5_000 : 60_000); return () => clearInterval(t) }, [load, running])

  const runNow = async () => {
    setBusy(true)
    try {
      const res = await fetch('/weekly/run', { method: 'POST' })
      if (!res.ok) throw new Error((await res.json()).detail || `HTTP ${res.status}`)
      await load()
    } catch (e) { setErr(String(e.message || e)) } finally { setBusy(false) }
  }

  if (err && !data) return <div style={box}>Could not load weekly picks: {err}</div>
  if (!data) return <div style={{ color: 'var(--muted)' }}>Loading weekly picks…</div>
  const pr = data.progress || {}
  const latest = data.latest
  const lastRun = data.runs?.[0]
  return (
    <div>
      <div style={{ display: 'flex', alignItems: 'baseline', gap: 12, marginBottom: 12, flexWrap: 'wrap' }}>
        <h2 style={{ margin: 0, color: '#fff', fontSize: 20 }}>Weekly Picks</h2>
        <span style={{ fontSize: 13, color: 'var(--muted)' }}>
          Swing trades held Monday to Friday, researched by an open-source model on a local machine.
        </span>
      </div>
      {data.role.research && (
        <div style={{ ...box, display: 'flex', gap: 16, alignItems: 'center', flexWrap: 'wrap' }}>
          <div style={{ flex: 1, minWidth: 260, fontSize: 13 }}>
            <div><strong style={{ color: '#fff' }}>Research machine</strong> · {data.model} · {data.schedule}</div>
            <div style={{ ...muted, color: data.llm?.ok ? 'var(--muted)' : 'var(--red)' }}>
              {data.llm?.ok ? 'Model ready.' : data.llm?.detail} Picks go to {data.push_target || 'nowhere (WEEKLY_PUSH_URL not set)'}.
            </div>
            {running && <div style={{ color: 'var(--yellow)', marginTop: 4 }}>Running: {pr.stage}{pr.total ? ` (${pr.done}/${pr.total})` : ''}</div>}
            {!running && lastRun?.status === 'failed' && <div style={{ color: 'var(--red)', marginTop: 4 }}>Last run failed: {lastRun.error}</div>}
            {!running && latest?.push && <div style={muted}>Last push: {latest.push.status}{latest.push.detail ? `: ${latest.push.detail}` : ''}</div>}
          </div>
          <button className="ap-btn" onClick={runNow} disabled={busy || running || !data.llm?.ok}>
            {running ? 'Researching…' : 'Run research now'}
          </button>
        </div>
      )}
      {err && <div style={{ ...box, color: 'var(--red)' }}>{err}</div>}
      <Research run={latest} />
      <Compare c={data.compare} />
      <Paper p={data.paper} />
      <div style={muted}>{data.disclaimer}</div>
    </div>
  )
}
