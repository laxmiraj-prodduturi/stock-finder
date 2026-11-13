import { useCallback, useEffect, useMemo, useState } from 'react'
import { markTop50Seen } from '../hooks/useTop50Alerts'

const LABEL_STYLE = {
  strong_buy:  { text: 'STRONG BUY',  color: '#00d68f', bg: 'rgba(0,214,143,0.16)' },
  buy:         { text: 'BUY',         color: '#7ee8b8', bg: 'rgba(0,214,143,0.08)' },
  hold:        { text: 'HOLD',        color: 'var(--muted)', bg: 'rgba(255,255,255,0.05)' },
  sell:        { text: 'SELL',        color: '#ff9a8a', bg: 'rgba(255,77,106,0.08)' },
  strong_sell: { text: 'STRONG SELL', color: '#ff4d6a', bg: 'rgba(255,77,106,0.16)' },
  avoid:       { text: 'AVOID',       color: '#ffc940', bg: 'rgba(255,201,64,0.10)' },
}
const LABEL_ORDER = ['strong_buy', 'buy', 'hold', 'sell', 'strong_sell', 'avoid']

function LabelBadge({ label }) {
  const s = LABEL_STYLE[label]
  if (!s) return <span style={{ color: 'var(--muted)' }}>—</span>
  return (
    <span style={{ fontSize: 11, fontWeight: 700, padding: '2px 7px', borderRadius: 5, color: s.color,
      background: s.bg, whiteSpace: 'nowrap' }}>{s.text}</span>
  )
}

function LabelPanel({ labels, onPick }) {
  const [busy, setBusy] = useState(false)
  const [msg, setMsg] = useState(null)
  async function refresh() {
    setBusy(true); setMsg(null)
    try {
      const res = await fetch('/top50/labels/refresh', { method: 'POST' })
      const d = await res.json()
      setMsg(d.status === 'ok' ? 'Labels updated. Reloading…' : (d.detail || d.status))
      if (d.status === 'ok') window.location.reload()
    } catch (e) { setMsg(e.message) } finally { setBusy(false) }
  }
  const changes = labels?.changes || []
  const left = labels?.left_list || []
  return (
    <div style={box}>
      <div style={{ display: 'flex', alignItems: 'baseline', gap: 10, flexWrap: 'wrap' }}>
        <div style={{ fontWeight: 700, color: '#fff' }}>📉 52-week labels</div>
        <div style={{ fontSize: 12, color: 'var(--muted)' }}>
          {labels?.label_date ? `Prices as of the ${labels.label_date} close` : 'No labels yet'}
          {labels?.schedule && ` · updated ${labels.schedule}`}
        </div>
        <button onClick={refresh} disabled={busy} className="ap-btn" style={{ marginLeft: 'auto', fontSize: 12, padding: '4px 10px' }}>
          {busy ? 'Labelling…' : '↻ Refresh labels'}
        </button>
      </div>
      {msg && <div style={{ fontSize: 12, color: 'var(--muted)', marginTop: 4 }}>{msg}</div>}
      {changes.length > 0 && (
        <div style={{ marginTop: 8 }}>
          <div style={{ fontSize: 12, color: 'var(--muted)', fontWeight: 600 }}>Label changes since the previous close</div>
          {changes.map(r => (
            <div key={r.symbol} style={{ fontSize: 13, padding: '4px 0' }}>
              <button onClick={() => onPick(r.symbol)} style={{ background: 'none', border: 'none', color: '#fff', fontWeight: 700, cursor: 'pointer', padding: 0, fontSize: 13 }}>{r.symbol}</button>{' '}
              <LabelBadge label={r.previous} /> → <LabelBadge label={r.label} />{' '}
              <span style={{ color: 'var(--muted)' }}>{r.reason}</span>
            </div>
          ))}
        </div>
      )}
      {left.length > 0 && (
        <div style={{ marginTop: 8 }}>
          <div style={{ fontSize: 12, color: 'var(--muted)', fontWeight: 600 }}>Left the list (fundamentals broke)</div>
          {left.map(r => (
            <div key={r.symbol} style={{ fontSize: 13, padding: '4px 0' }}>
              <strong style={{ color: '#fff' }}>{r.symbol}</strong> <LabelBadge label={r.label} />{' '}
              <span style={{ color: 'var(--muted)' }}>{r.reason}</span>
            </div>
          ))}
        </div>
      )}
      {labels?.rules && (
        <div style={{ fontSize: 11, color: 'var(--muted)', marginTop: 8, lineHeight: 1.5 }}>
          Strong buy: {Math.round(labels.rules.strong_buy * 100)}–{Math.round(labels.rules.avoid * 100)}% below the 52-week high,
          back above the 20-day average, EV/EBITDA at or below the theme median · Buy: {Math.round(labels.rules.buy * 100)}–{Math.round(labels.rules.avoid * 100)}% below
          without all of those · Hold: under {Math.round(labels.rules.buy * 100)}% off · Sell: new 52-week high in the last {labels.rules.new_high_sessions} sessions ·
          Strong sell: left the list on a failed filter (last {labels.rules.strong_sell_days} days) · Avoid: more than {Math.round(labels.rules.avoid * 100)}% below.
          Untested rules, not advice.
        </div>
      )}
    </div>
  )
}

const TIER_STYLE = {
  core:     { label: 'Core',     color: '#4d8fff' },
  growth:   { label: 'Growth',   color: '#00d68f' },
  emerging: { label: 'Emerging', color: '#ffc940' },
}
const COMPONENTS = [
  ['sector', 'Sector tailwind', 25],
  ['growth', 'Growth', 20],
  ['quality', 'Quality', 20],
  ['moat', 'Moat (proxy)', 15],
  ['management', 'Mgmt (proxy)', 10],
  ['valuation', 'Valuation', 10],
]

function pct(v, d = 1) {
  const n = Number(v)
  return v == null || !Number.isFinite(n) ? 'N/A' : `${(n * 100).toFixed(d)}%`
}
function num(v, d = 1) {
  const n = Number(v)
  return v == null || !Number.isFinite(n) ? 'N/A' : n.toFixed(d)
}
function cap(v) {
  if (!v) return 'N/A'
  if (v >= 1e12) return `$${(v / 1e12).toFixed(2)}T`
  if (v >= 1e9) return `$${(v / 1e9).toFixed(1)}B`
  return `$${(v / 1e6).toFixed(0)}M`
}
function fy(d) { return d ? `FY${d.slice(0, 4)}` : '' }

const box = {
  background: 'var(--bg-card)', border: '1px solid var(--border)', borderRadius: 'var(--radius)',
  padding: '14px 16px', marginBottom: 14,
}
const th = { textAlign: 'left', padding: '6px 8px', color: 'var(--muted)', fontWeight: 600, fontSize: 11,
  textTransform: 'uppercase', letterSpacing: 0.4, whiteSpace: 'nowrap', borderBottom: '1px solid var(--border)' }
const td = { padding: '7px 8px', borderBottom: '1px solid rgba(255,255,255,0.04)', whiteSpace: 'nowrap',
  fontVariantNumeric: 'tabular-nums' }

// ── Alerts ──────────────────────────────────────────────────────────────────

function ChangeItem({ c, onPick }) {
  const entered = c.change === 'entered'
  return (
    <div style={{ display: 'flex', gap: 10, padding: '8px 0', borderBottom: '1px solid rgba(255,255,255,0.05)' }}>
      <span style={{
        flex: '0 0 auto', fontSize: 11, fontWeight: 700, padding: '2px 7px', borderRadius: 5, height: 'fit-content',
        color: entered ? 'var(--green)' : 'var(--red)',
        background: entered ? 'rgba(0,214,143,0.12)' : 'rgba(255,77,106,0.12)',
      }}>{entered ? '▲ ENTERED' : '▼ EXITED'}</span>
      <div style={{ fontSize: 13, lineHeight: 1.45 }}>
        <button onClick={() => onPick(c.symbol)} style={{
          background: 'none', border: 'none', color: '#fff', fontWeight: 700, cursor: 'pointer', padding: 0,
          fontSize: 13, marginRight: 6,
        }}>{c.symbol}</button>
        <span style={{ color: 'var(--text)' }}>{c.reason}</span>
      </div>
    </div>
  )
}

function Alerts({ run, changes, onPick }) {
  const [history, setHistory] = useState(null)
  const [open, setOpen] = useState(false)

  async function loadHistory() {
    setOpen(o => !o)
    if (history) return
    try {
      const res = await fetch('/top50/changes?limit=500')
      const data = await res.json()
      setHistory(data.changes || [])
    } catch { setHistory([]) }
  }

  const grouped = useMemo(() => {
    const g = {}
    for (const c of history || []) (g[c.run_date] ||= []).push(c)
    return Object.entries(g)
  }, [history])

  const entered = changes.filter(c => c.change === 'entered')
  const exited = changes.filter(c => c.change === 'exited')

  return (
    <div style={box}>
      <div style={{ display: 'flex', alignItems: 'baseline', gap: 10, marginBottom: 6, flexWrap: 'wrap' }}>
        <div style={{ fontWeight: 700, color: '#fff' }}>🔔 Changes in the {run.run_date} refresh</div>
        <div style={{ fontSize: 12, color: 'var(--muted)' }}>
          {run.summary?.baseline ? 'Starting list: entered/exited alerts begin with the next weekly refresh.'
            : `${entered.length} entered · ${exited.length} exited`}
        </div>
        <button onClick={loadHistory} className="ap-btn" style={{ marginLeft: 'auto', fontSize: 12, padding: '4px 10px' }}>
          {open ? 'Hide history' : 'All past changes'}
        </button>
      </div>
      {!run.summary?.baseline && changes.length === 0 && (
        <div style={{ fontSize: 13, color: 'var(--muted)' }}>No stock entered or left the list.</div>
      )}
      {[...entered, ...exited].map(c => <ChangeItem key={c.id} c={c} onPick={onPick} />)}
      {open && (
        <div style={{ marginTop: 12 }}>
          {history == null && <div style={{ fontSize: 12, color: 'var(--muted)' }}>Loading…</div>}
          {history && grouped.length === 0 && <div style={{ fontSize: 12, color: 'var(--muted)' }}>No changes recorded yet.</div>}
          {grouped.map(([day, items]) => (
            <div key={day} style={{ marginTop: 10 }}>
              <div style={{ fontSize: 12, color: 'var(--muted)', fontWeight: 600 }}>{day}</div>
              {items.map(c => <ChangeItem key={c.id} c={c} onPick={onPick} />)}
            </div>
          ))}
        </div>
      )}
    </div>
  )
}

// ── Detail row ──────────────────────────────────────────────────────────────

function Breakdown({ row }) {
  const note = row.note
  return (
    <div style={{ padding: '12px 8px 16px', display: 'grid', gridTemplateColumns: 'minmax(260px, 1fr) minmax(260px, 1.2fr)', gap: 20 }}>
      <div>
        <div style={{ fontSize: 12, color: 'var(--muted)', marginBottom: 6 }}>
          {row.scored_by === 'ai' ? 'Claude\'s score' : 'Numbers-based score'} · fundamentals as of {fy(row.latest_fy) || 'N/A'} (Finnhub, fetched {row.profile_date || 'N/A'}) · price {row.price_date || 'N/A'}
        </div>
        {COMPONENTS.map(([k, label, max]) => {
          const v = row.components[k]
          return (
            <div key={k} style={{ marginBottom: 7 }}>
              <div style={{ display: 'flex', justifyContent: 'space-between', fontSize: 12 }}>
                <span>{label}</span>
                <span>
                  <strong>{num(v, 1)} / {max}</strong>
                  {row.scored_by === 'ai' && (
                    <span style={{ color: 'var(--muted)', marginLeft: 6 }} title="numbers-based reference score">
                      (ref {num(row.reference_components[k], 1)})
                    </span>
                  )}
                </span>
              </div>
              <div style={{ height: 5, background: 'rgba(255,255,255,0.07)', borderRadius: 3, margin: '3px 0' }}>
                <div style={{ width: `${Math.min(100, (v / max) * 100)}%`, height: '100%', borderRadius: 3, background: 'var(--blue)' }} />
              </div>
              <div style={{ fontSize: 11, color: 'var(--muted)', whiteSpace: 'normal' }}>{row.component_notes[k]}</div>
            </div>
          )
        })}
        {row.label52 && (
          <div style={{ marginTop: 10, fontSize: 12, whiteSpace: 'normal' }}>
            <LabelBadge label={row.label52.label} />{' '}
            <span>{row.label52.reason}</span>
            <div style={{ color: 'var(--muted)', fontSize: 11, marginTop: 2 }}>
              Close {row.label52.price?.toFixed(2)} · 52-week high {row.label52.high_52w?.toFixed(2)} ({row.label52.high_date}) · 20-day average {row.label52.sma20?.toFixed(2)}
            </div>
          </div>
        )}
        {row.criteria_failed?.length > 0 && (
          <div style={{ marginTop: 8 }}>
            {row.criteria_failed.map(f => (
              <div key={f} style={{ fontSize: 12, color: 'var(--red)', whiteSpace: 'normal' }}>✗ Near-miss: {f}</div>
            ))}
          </div>
        )}
        {row.flags.length > 0 && (
          <div style={{ marginTop: 8 }}>
            {row.flags.map(f => (
              <div key={f} style={{ fontSize: 12, color: 'var(--yellow)', whiteSpace: 'normal' }}>⚠ {f}</div>
            ))}
          </div>
        )}
        {row.info_stale && (
          <div style={{ fontSize: 12, color: 'var(--yellow)', marginTop: 4 }}>
            Not in today's Yahoo screen; figures are from the last cached copy.
          </div>
        )}
      </div>
      <div style={{ whiteSpace: 'normal' }}>
        <div style={{ fontSize: 12, color: 'var(--muted)', marginBottom: 6 }}>
          Claude's analysis <span style={{ color: 'var(--yellow)' }}>· opinion based on the facts on the left, not data</span>
        </div>
        {!note && <div style={{ fontSize: 13, color: 'var(--muted)' }}>This list was built by the numbers-based fallback, so there is no analysis.</div>}
        {note && (
          <div style={{ fontSize: 13, lineHeight: 1.5, display: 'grid', gap: 8 }}>
            <div><strong>Thesis.</strong> {note.thesis}</div>
            <div><strong>Key catalyst.</strong> {note.catalyst}</div>
            <div><strong>Biggest risk.</strong> {note.biggest_risk}</div>
            <div><strong>Would sell if.</strong> {note.thesis_breaker}</div>
            <div style={{ color: 'var(--muted)', fontSize: 12 }}>
              Moat type: {String(note.moat_type || '').replaceAll('_', ' ')}
            </div>
          </div>
        )}
      </div>
    </div>
  )
}

// ── Page ────────────────────────────────────────────────────────────────────

export default function Top50() {
  const [data, setData] = useState(null)
  const [error, setError] = useState(null)
  const [tier, setTier] = useState('all')
  const [theme, setTheme] = useState('all')
  const [label, setLabel] = useState('all')
  const [expanded, setExpanded] = useState(null)
  const [progress, setProgress] = useState(null)

  const load = useCallback(async () => {
    try {
      const res = await fetch('/top50/latest')
      const d = await res.json()
      if (!res.ok) throw new Error(d.detail || `HTTP ${res.status}`)
      setData(d)
      setProgress(d.progress)
      setError(null)
      if (d.run) markTop50Seen(d.run.id)
    } catch (e) { setError(e.message) }
  }, [])

  useEffect(() => { load() }, [load])

  // Poll while a refresh runs, then reload the list
  useEffect(() => {
    if (!progress?.running) return
    const t = setInterval(async () => {
      try {
        const res = await fetch('/top50/status')
        const s = await res.json()
        setProgress(s.progress)
        if (!s.progress.running) load()
      } catch { /* keep polling */ }
    }, 3000)
    return () => clearInterval(t)
  }, [progress?.running, load])

  async function refresh() {
    const res = await fetch('/top50/refresh', { method: 'POST' })
    const d = await res.json()
    setProgress(d.progress || { running: true, stage: 'starting' })
  }

  function pick(sym) {
    setTier('all'); setTheme('all'); setLabel('all'); setExpanded(sym)
    setTimeout(() => document.getElementById(`t50-${sym}`)?.scrollIntoView({ behavior: 'smooth', block: 'center' }), 50)
  }

  if (error) return <div className="error-banner">Error: {error}</div>
  if (!data) return <div style={{ color: 'var(--muted)' }}>Loading…</div>

  const run = data.run
  const rows = data.rows.filter(r => (tier === 'all' || r.tier === tier) && (theme === 'all' || r.theme_id === theme)
    && (label === 'all' || r.label52?.label === label))
  const s = run?.summary || {}
  const themeName = Object.fromEntries((data.themes || []).map(t => [t.id, t.name]))

  return (
    <div>
      <div style={{ display: 'flex', alignItems: 'center', gap: 12, marginBottom: 12, flexWrap: 'wrap' }}>
        <div>
          <h2 style={{ fontSize: 18, color: '#fff' }}>Top 50 long-term holdings</h2>
          <div style={{ fontSize: 12, color: 'var(--muted)' }}>
            S&amp;P 1500 stocks in structurally growing sectors: Yahoo screener → Finnhub fundamentals → data filters → Claude picks.
            {data.schedule ? ` Refreshed ${data.schedule}.` : ' Automatic refresh is off.'}
            {run && <> Last refresh: {new Date(run.finished_at).toLocaleString()} ({run.trigger}).</>}
          </div>
        </div>
        <button className="ap-btn" onClick={refresh} disabled={progress?.running}
          style={{ marginLeft: 'auto', fontSize: 13, padding: '7px 14px' }}>
          {progress?.running
            ? `Refreshing: ${progress.stage}${progress.total ? ` ${progress.done}/${progress.total}` : ''}…`
            : '↻ Refresh now'}
        </button>
      </div>

      {!run && (
        <div style={box}>
          No list yet. Press <strong>Refresh now</strong> to build one (about 6–8 minutes: Yahoo screener, then
          Finnhub fundamentals for ~400 stocks, then Claude). After that it refreshes by itself once a week.
        </div>
      )}

      {run && <Alerts run={run} changes={data.changes || []} onPick={pick} />}

      {run && <LabelPanel labels={data.labels} onPick={pick} />}

      {run && (
        <div style={{ ...box, fontSize: 12, color: 'var(--muted)', display: 'flex', gap: 18, flexWrap: 'wrap' }}>
          <span>Yahoo screen: <strong style={{ color: '#fff' }}>{s.screened}</strong> of {s.universe} → <strong style={{ color: '#fff' }}>{s.passed}</strong> pass every filter + <strong style={{ color: '#fff' }}>{s.near_miss ?? 0}</strong> near-misses → <strong style={{ color: '#fff' }}>{s.list_size}</strong> listed ({s.near_miss_listed ?? 0} near-misses)</span>
          <span>Caps: {s.cap_mix?.large} large · {s.cap_mix?.mid} mid · {s.cap_mix?.small} small</span>
          <span>Tiers: {s.tiers?.core || 0} core · {s.tiers?.growth || 0} growth · {s.tiers?.emerging || 0} emerging</span>
          <span>
            Data gaps: {s.data_gaps?.members_without_5y_cagr ?? 0} listed without a 5-yr revenue CAGR
            {s.data_gaps?.finnhub_missing ? ` · ${s.data_gaps.finnhub_missing} stocks with no Finnhub data` : ''}
            {s.data_gaps?.finnhub_failed_used_cache ? ` · ${s.data_gaps.finnhub_failed_used_cache} on cached Finnhub data` : ''}
          </span>
          <span>
            {run.summary?.mode === 'ai'
              ? <>Picked by Claude ({run.summary.ai?.usage?.model}) from {run.summary.ai?.candidates} candidates · cost ≈ ${num(run.summary.ai?.usage?.est_cost_usd, 2)}</>
              : <span style={{ color: 'var(--yellow)' }}>Numbers-based list (Claude not used: {run.summary?.ai?.off || run.summary?.ai?.error || 'unknown'})</span>}
          </span>
          {s.list_size < 50 && (
            <span style={{ color: 'var(--yellow)' }}>
              Only {s.list_size} stocks qualify today (full passes plus near-misses); the list isn't padded with stocks that miss by more.
            </span>
          )}
        </div>
      )}

      {run && (
        <div style={{ display: 'flex', gap: 8, marginBottom: 10, flexWrap: 'wrap', alignItems: 'center' }}>
          {['all', 'core', 'growth', 'emerging'].map(t => (
            <button key={t} onClick={() => setTier(t)} className={`nav-tab ${tier === t ? 'nav-tab--active' : ''}`}>
              {t === 'all' ? `All (${data.rows.length})` : `${TIER_STYLE[t].label} (${data.rows.filter(r => r.tier === t).length})`}
            </button>
          ))}
          <select value={label} onChange={e => setLabel(e.target.value)} style={{
            marginLeft: 'auto', background: 'var(--bg-form)', color: 'var(--text)', border: '1px solid var(--border)',
            borderRadius: 6, padding: '5px 8px', fontSize: 12,
          }}>
            <option value="all">All 52W labels</option>
            {LABEL_ORDER.map(l => (
              <option key={l} value={l}>{LABEL_STYLE[l].text} ({data.rows.filter(r => r.label52?.label === l).length})</option>
            ))}
          </select>
          <select value={theme} onChange={e => setTheme(e.target.value)} style={{
            marginLeft: 'auto', background: 'var(--bg-form)', color: 'var(--text)', border: '1px solid var(--border)',
            borderRadius: 6, padding: '5px 8px', fontSize: 12,
          }}>
            <option value="all">All themes</option>
            {(data.themes || []).map(t => (
              <option key={t.id} value={t.id}>{t.name} ({s.by_theme?.[t.id] || 0})</option>
            ))}
          </select>
        </div>
      )}

      {run && (
        <div style={{ ...box, padding: 0, overflowX: 'auto' }}>
          <table style={{ width: '100%', borderCollapse: 'collapse', fontSize: 13 }}>
            <thead>
              <tr>
                {['#', 'Company', '52W label', 'Theme', 'Mkt cap', 'Rev CAGR', 'ROIC (avg)', 'D/E', 'P/E', 'PEG', 'EV/EBITDA vs peers', 'Score', 'Tier'].map(h => (
                  <th key={h} style={th}>{h}</th>
                ))}
              </tr>
            </thead>
            <tbody>
              {rows.map(r => (
                <FragmentRow key={r.symbol} r={r} themeName={themeName}
                  expanded={expanded === r.symbol} onToggle={() => setExpanded(expanded === r.symbol ? null : r.symbol)} />
              ))}
            </tbody>
          </table>
        </div>
      )}

      {s.mode === 'ai' && <AiReview ai={s.ai} themeName={themeName} />}

      {data.themes && <ThemeTable themes={data.themes} byTheme={s.by_theme || {}} views={s.ai?.sector_views} />}

      {data.rules && (
        <div style={{ fontSize: 12, color: 'var(--muted)', margin: '10px 2px', lineHeight: 1.6 }}>
          How the list moves: a new stock enters when it ranks in the top {data.rules.enter_rank} (or fills a free slot);
          a listed stock stays while it passes every filter and ranks in the top {data.rules.keep_rank}. That buffer
          stops stocks near #50 from flipping in and out on ordinary price moves. No theme may hold more than {data.rules.max_per_theme} of the 50.
          Criteria: revenue CAGR ≥ 15%, average ROIC or ROE ≥ 15%, debt/equity within the theme's limit. A near-miss
          misses exactly one of these by a small margin (CAGR ≥ 10%, ROIC/ROE ≥ 12%, debt/equity ≤ 1.0) and is marked.
          Always excluded: negative free cash flow, market cap under $1B, price under $5, listed under 2 years, tobacco.
        </div>
      )}
      <div style={{ fontSize: 12, color: 'var(--muted)', margin: '6px 2px 0' }}>{data.disclaimer}</div>
    </div>
  )
}

function FragmentRow({ r, themeName, expanded, onToggle }) {
  const t = TIER_STYLE[r.tier]
  const rel = r.ev_ebitda && r.peer_ev_ebitda ? r.ev_ebitda / r.peer_ev_ebitda : null
  return (
    <>
      <tr id={`t50-${r.symbol}`} onClick={onToggle} style={{ cursor: 'pointer', background: expanded ? 'rgba(77,143,255,0.06)' : undefined }}>
        <td style={{ ...td, color: 'var(--muted)' }}>{r.position}</td>
        <td style={td}>
          <strong style={{ color: '#fff' }}>{r.symbol}</strong>
          <span style={{ color: 'var(--muted)', marginLeft: 6, fontSize: 12 }}>{(r.name || '').slice(0, 26)}</span>
          {r.criteria_status === 'near_miss' && <span title={`near-miss: ${r.criteria_failed[0]}`} style={{ marginLeft: 6, color: 'var(--red)', fontSize: 11 }}>near-miss</span>}
          {r.flags.some(f => f.startsWith('priced for perfection')) && <span title="priced for perfection" style={{ marginLeft: 6, color: 'var(--yellow)' }}>⚠</span>}
        </td>
        <td style={td} title={r.label52?.reason}>
          <LabelBadge label={r.label52?.label} />
          {r.label52?.drawdown != null && (
            <span style={{ color: 'var(--muted)', fontSize: 11, marginLeft: 6 }}>−{(r.label52.drawdown * 100).toFixed(0)}%</span>
          )}
        </td>
        <td style={{ ...td, fontSize: 12 }}>{themeName[r.theme_id] || r.theme}</td>
        <td style={td}>{cap(r.market_cap)}</td>
        <td style={td} title={r.rev_cagr_span}>{pct(r.rev_cagr)}<span style={{ color: 'var(--muted)', fontSize: 11 }}> {r.rev_cagr_span ? r.rev_cagr_span.replace('→', '–') : ''}</span></td>
        <td style={td}>{pct(r.roic_avg ?? r.roe_avg)}</td>
        <td style={td}>{num(r.debt_to_equity, 2)}</td>
        <td style={td}>{num(r.pe)}</td>
        <td style={td}>{num(r.peg, 2)}</td>
        <td style={td}>{num(r.ev_ebitda)}{rel && <span style={{ color: rel > 1.3 ? 'var(--yellow)' : 'var(--muted)', fontSize: 11 }}> ({rel.toFixed(1)}×)</span>}</td>
        <td style={{ ...td, fontWeight: 700, color: '#fff' }}>{num(r.score)}</td>
        <td style={td}><span style={{ color: t.color, fontWeight: 600, fontSize: 12 }}>{t.label}</span></td>
      </tr>
      {expanded && (
        <tr><td colSpan={13} style={{ borderBottom: '1px solid var(--border)' }}><Breakdown row={r} /></td></tr>
      )}
    </>
  )
}

function AiReview({ ai, themeName }) {
  const risks = ai?.portfolio_risks || {}
  return (
    <details style={box}>
      <summary style={{ cursor: 'pointer', fontWeight: 700, color: '#fff' }}>Claude's portfolio review</summary>
      <div style={{ fontSize: 13, lineHeight: 1.55, marginTop: 10, display: 'grid', gap: 6 }}>
        {['concentration', 'macro', 'currency', 'regulatory'].map(k => risks[k] && (
          <div key={k}><strong style={{ textTransform: 'capitalize' }}>{k} risk.</strong> {risks[k]}</div>
        ))}
        {ai?.data_gaps && <div><strong>Data gaps.</strong> {ai.data_gaps}</div>}
        {ai?.notes?.length > 0 && (
          <div style={{ fontSize: 12, color: 'var(--muted)' }}>
            Corrected by the code checks: {ai.notes.join('; ')}
          </div>
        )}
      </div>
    </details>
  )
}

function ThemeTable({ themes, byTheme, views }) {
  const view = Object.fromEntries((views || []).map(v => [v.theme_id, v]))
  return (
    <details style={box}>
      <summary style={{ cursor: 'pointer', fontWeight: 700, color: '#fff' }}>Sector themes and why they were chosen</summary>
      <div style={{ fontSize: 12, color: 'var(--muted)', margin: '8px 0' }}>
        The theme list is a hand-made opinion and is not refreshed daily; Claude ranks the themes on each run.
        Expected growth rates are shown only where a source is given.
      </div>
      <div style={{ overflowX: 'auto' }}>
        <table style={{ width: '100%', borderCollapse: 'collapse', fontSize: 12 }}>
          <thead><tr>{['#', 'Theme', 'Structural driver', 'Expected CAGR', 'Cycle', 'Key risks', "Claude's view", 'Listed'].map(h => <th key={h} style={th}>{h}</th>)}</tr></thead>
          <tbody>
            {themes.map(t => (
              <tr key={t.id}>
                <td style={td}>{t.rank}</td>
                <td style={{ ...td, fontWeight: 700, color: '#fff' }}>{t.name}</td>
                <td style={{ ...td, whiteSpace: 'normal', minWidth: 220 }}>{t.driver}</td>
                <td style={{ ...td, whiteSpace: 'normal', minWidth: 120 }}>{t.expected_cagr}</td>
                <td style={td}>{t.cycle}</td>
                <td style={{ ...td, whiteSpace: 'normal', minWidth: 200 }}>{t.risks}</td>
                <td style={{ ...td, whiteSpace: 'normal', minWidth: 200 }}>
                  {view[t.id] ? <>#{view[t.id].conviction_rank} · {view[t.id].cycle} · {view[t.id].comment}</> : '—'}
                </td>
                <td style={td}>{byTheme[t.id] || 0}</td>
              </tr>
            ))}
          </tbody>
        </table>
      </div>
    </details>
  )
}
