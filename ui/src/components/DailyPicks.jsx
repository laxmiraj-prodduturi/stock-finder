import { useEffect, useState, useCallback } from 'react'

const TIER_COLOR = { S: '#ff4d4d', A: '#ff9500', B: '#ffd60a', C: '#34c759' }
const TIER_BG    = { S: 'rgba(255,77,77,0.12)', A: 'rgba(255,149,0,0.12)', B: 'rgba(255,214,10,0.12)', C: 'rgba(52,199,89,0.12)' }

// Chart-state labels. These describe the chart; they are not trade signals.
const STATE_STYLE = {
  setup_detected: { label: 'SETUP DETECTED', color: '#ffb340' },
  forming:        { label: 'FORMING',        color: '#6ec6ff' },
  extended:       { label: 'EXTENDED',       color: 'var(--muted)' },
  no_setup:       { label: 'NO SETUP',       color: 'var(--muted)' },
  premarket:      { label: 'PRE-MARKET',     color: '#6ec6ff' },
}
const SETUP_NAME = { orb_breakout: 'Opening-range breakout', vwap_pullback: 'VWAP pullback' }

function fmt(n, d = 2) {
  const v = Number(n)
  return Number.isFinite(v) ? v.toFixed(d) : '—'
}
function fmtVol(n) {
  if (!n) return '—'
  if (n >= 1e6) return (n / 1e6).toFixed(1) + 'M'
  if (n >= 1e3) return (n / 1e3).toFixed(0) + 'K'
  return String(n)
}
function fmtPct(n) {
  const v = Number(n)
  if (!Number.isFinite(v)) return '—'
  return (v > 0 ? '+' : '') + v.toFixed(2) + '%'
}

// ── VWAP Level Bar ─────────────────────────────────────────────────────────

function LevelBar({ plan }) {
  if (!plan || plan.error) return null
  const { prev_low, prev_high, entry_price, target_price, stop_price,
          vwap_zone_low, vwap_zone_high, pm_price } = plan

  const lo  = Math.min(prev_low,  stop_price,  pm_price) * 0.998
  const hi  = Math.max(prev_high, target_price, pm_price) * 1.002
  const rng = hi - lo

  function pct(v) { return `${Math.max(0, Math.min(100, ((v - lo) / rng) * 100)).toFixed(1)}%` }

  const markers = [
    { label: 'Stop',   price: stop_price,   color: '#ff4d4d', above: false },
    { label: 'Prev L', price: prev_low,      color: '#888',    above: false },
    { label: 'Entry',  price: entry_price,   color: '#fff',    above: true  },
    { label: 'Prev C', price: plan.prev_close, color: '#aaa',  above: true  },
    { label: 'VWAP ▲', price: vwap_zone_high, color: '#6ec6ff', above: false },
    { label: 'Target', price: target_price,  color: '#34c759', above: true  },
    { label: 'Prev H', price: prev_high,     color: '#888',    above: true  },
    { label: 'PM',     price: pm_price,      color: '#ffd60a', above: false },
  ]

  return (
    <div style={{ position: 'relative', height: 80, margin: '12px 0 20px' }}>
      {/* Track */}
      <div style={{
        position: 'absolute', left: 0, right: 0, top: '50%',
        height: 2, background: 'rgba(255,255,255,0.1)', transform: 'translateY(-50%)',
      }} />
      {/* VWAP zone band */}
      <div style={{
        position: 'absolute',
        left:  pct(vwap_zone_low),
        width: `${((vwap_zone_high - vwap_zone_low) / rng * 100).toFixed(1)}%`,
        top: '30%', height: '40%',
        background: 'rgba(110,198,255,0.15)',
        border: '1px solid rgba(110,198,255,0.4)',
        borderRadius: 3,
      }} />
      {/* Markers */}
      {markers.map((m, i) => (
        <div key={i} style={{
          position: 'absolute',
          left: pct(m.price),
          transform: 'translateX(-50%)',
          top: m.above ? 0 : '60%',
          display: 'flex', flexDirection: 'column', alignItems: 'center', gap: 2,
        }}>
          <div style={{
            width: 2, height: m.above ? 20 : 20,
            background: m.color, opacity: 0.8,
          }} />
          <div style={{ fontSize: 9, color: m.color, whiteSpace: 'nowrap', fontWeight: 600 }}>
            {m.label}
          </div>
          <div style={{ fontSize: 9, color: m.color, whiteSpace: 'nowrap' }}>
            ${fmt(m.price)}
          </div>
        </div>
      ))}
    </div>
  )
}

// ── Trade Plan Panel ───────────────────────────────────────────────────────

function TradePlan({ plan, loading }) {
  if (loading) return (
    <div style={{ padding: '20px 0', textAlign: 'center', color: 'var(--muted)' }}>
      Calculating trade plan…
    </div>
  )
  if (!plan) return null
  if (plan.error) return (
    <div style={{ color: 'var(--red)', padding: '12px 0', fontSize: 13 }}>
      Could not compute plan: {plan.error}
    </div>
  )

  const isLong = plan.direction === 'long'
  const dirColor = isLong ? 'var(--green)' : 'var(--red)'
  const gapColor = plan.gap_pct > 0 ? 'var(--green)' : plan.gap_pct < 0 ? 'var(--red)' : 'var(--muted)'

  return (
    <div style={{ borderTop: '1px solid rgba(255,255,255,0.08)', paddingTop: 16, marginTop: 4 }}>

      {/* Direction + Gap */}
      <div style={{ display: 'flex', gap: 12, marginBottom: 14, flexWrap: 'wrap', alignItems: 'center' }}>
        <span style={{
          fontWeight: 700, fontSize: 13, padding: '3px 10px', borderRadius: 5,
          background: isLong ? 'rgba(52,199,89,0.15)' : 'rgba(255,77,77,0.15)',
          color: dirColor, border: `1px solid ${dirColor}`,
        }}>
          {isLong ? '▲ LONG' : '▼ SHORT'} SETUP
        </span>
        <span style={{ fontSize: 12, color: gapColor }}>
          Gap {fmtPct(plan.gap_pct)} · PM ${fmt(plan.pm_price)}
        </span>
        <span style={{ fontSize: 12, color: 'var(--muted)' }}>
          ATR ${fmt(plan.atr)} · Avg Vol {fmtVol(plan.avg_volume_10d)}
        </span>
      </div>

      {/* Level Bar */}
      <LevelBar plan={plan} />

      {/* Steps grid */}
      <div style={{ display: 'grid', gridTemplateColumns: '1fr 1fr', gap: 10, marginBottom: 14 }}>

        {/* Step 1 — Pre-market levels */}
        <div style={{ background: 'rgba(255,255,255,0.03)', borderRadius: 8, padding: '10px 12px', border: '1px solid rgba(255,255,255,0.07)' }}>
          <div style={{ fontSize: 11, color: 'var(--muted)', fontWeight: 600, marginBottom: 8, letterSpacing: 0.5 }}>
            STEP 1 — PRE-MARKET LEVELS
          </div>
          {[
            { label: `Prev Close${plan.prev_date ? ` (${plan.prev_date.slice(5)})` : ''}`, val: `$${fmt(plan.prev_close)}`, color: '#aaa' },
            { label: 'Prev High',  val: `$${fmt(plan.prev_high)}`,  color: 'var(--green)' },
            { label: 'Prev Low',   val: `$${fmt(plan.prev_low)}`,   color: 'var(--red)' },
            { label: 'PM Price',   val: `$${fmt(plan.pm_price)}`,   color: 'var(--yellow)' },
            { label: plan.vwap_source === 'live' ? 'VWAP Zone (live)' : 'VWAP Zone (estimate)',
              val: `$${fmt(plan.vwap_zone_low)}–$${fmt(plan.vwap_zone_high)}`, color: '#6ec6ff' },
          ].map(r => (
            <div key={r.label} style={{ display: 'flex', justifyContent: 'space-between', marginBottom: 4, fontSize: 12 }}>
              <span style={{ color: 'var(--muted)' }}>{r.label}</span>
              <span style={{ fontWeight: 600, color: r.color }}>{r.val}</span>
            </div>
          ))}
        </div>

        {/* Step 4 — Entry execution */}
        <div style={{ background: 'rgba(255,255,255,0.03)', borderRadius: 8, padding: '10px 12px', border: '1px solid rgba(255,255,255,0.07)' }}>
          <div style={{ fontSize: 11, color: 'var(--muted)', fontWeight: 600, marginBottom: 8, letterSpacing: 0.5 }}>
            STEP 4 — ENTRY EXECUTION
          </div>
          {[
            { label: `${isLong ? 'BUY' : 'SELL SHORT'} ${plan.quantity} shares`, val: `@ $${fmt(plan.entry_price)}`, color: '#fff', bold: true },
            { label: 'Target (limit)',  val: `$${fmt(plan.target_price)}`, color: 'var(--green)' },
            { label: 'Stop (auto)',     val: `$${fmt(plan.stop_price)}`,   color: 'var(--red)' },
            { label: 'R:R ratio',       val: `1:${fmt(plan.rr_ratio, 1)}`, color: 'var(--yellow)' },
            ...(plan.max_entry != null
              ? [{ label: "Don't chase past", val: `$${fmt(plan.max_entry)}`, color: 'var(--muted)' }]
              : []),
            ...(plan.entry_type ? [{ label: 'Entry', val: plan.entry_type, color: 'var(--muted)' }] : []),
          ].map(r => (
            <div key={r.label} style={{ display: 'flex', justifyContent: 'space-between', marginBottom: 4, fontSize: 12 }}>
              <span style={{ color: 'var(--muted)' }}>{r.label}</span>
              <span style={{ fontWeight: r.bold ? 700 : 600, color: r.color }}>{r.val}</span>
            </div>
          ))}
        </div>
      </div>

      {/* Outcome scenarios */}
      <div style={{ display: 'grid', gridTemplateColumns: '1fr 1fr', gap: 8, marginBottom: 14 }}>
        <div style={{ background: 'rgba(52,199,89,0.08)', border: '1px solid rgba(52,199,89,0.3)', borderRadius: 8, padding: '10px 12px' }}>
          <div style={{ fontSize: 12, color: 'var(--green)', fontWeight: 700, marginBottom: 4 }}>
            ✅ WIN — hits ${fmt(plan.target_price)}
          </div>
          <div style={{ fontSize: 20, fontWeight: 700, color: 'var(--green)' }}>
            +${fmt(plan.max_gain)}
          </div>
          <div style={{ fontSize: 11, color: 'var(--muted)' }}>{plan.quantity} shares × ${fmt(plan.target_gain)}</div>
        </div>
        <div style={{ background: 'rgba(255,77,77,0.08)', border: '1px solid rgba(255,77,77,0.3)', borderRadius: 8, padding: '10px 12px' }}>
          <div style={{ fontSize: 12, color: 'var(--red)', fontWeight: 700, marginBottom: 4 }}>
            ❌ LOSS — hits ${fmt(plan.stop_price)}
          </div>
          <div style={{ fontSize: 20, fontWeight: 700, color: 'var(--red)' }}>
            −${fmt(plan.max_loss)}
          </div>
          <div style={{ fontSize: 11, color: 'var(--muted)' }}>{plan.quantity} shares × ${fmt(plan.stop_loss)}</div>
        </div>
      </div>

      {/* Notes */}
      <div style={{ background: 'rgba(255,255,255,0.02)', borderRadius: 8, padding: '10px 12px', border: '1px solid rgba(255,255,255,0.06)' }}>
        <div style={{ fontSize: 11, color: 'var(--muted)', fontWeight: 600, marginBottom: 8, letterSpacing: 0.5 }}>
          EXECUTION NOTES
        </div>
        {(plan.notes || []).map((note, i) => (
          <div key={i} style={{ display: 'flex', gap: 8, marginBottom: 5, fontSize: 12, color: 'rgba(255,255,255,0.75)' }}>
            <span style={{ color: 'var(--muted)', flexShrink: 0 }}>›</span>
            <span>{note}</span>
          </div>
        ))}
      </div>
    </div>
  )
}

// ── News Strip ─────────────────────────────────────────────────────────────

function NewsStrip({ news }) {
  if (!news || news.length === 0) return null
  return (
    <div style={{ marginTop: 10, borderTop: '1px solid rgba(255,255,255,0.06)', paddingTop: 8 }}>
      {news.map((item, i) => (
        <a
          key={i}
          href={item.url}
          target="_blank"
          rel="noopener noreferrer"
          onClick={e => e.stopPropagation()}
          style={{
            display: 'block',
            fontSize: 11,
            color: 'rgba(255,255,255,0.55)',
            textDecoration: 'none',
            marginBottom: 4,
            lineHeight: 1.4,
            overflow: 'hidden',
            textOverflow: 'ellipsis',
            whiteSpace: 'nowrap',
          }}
        >
          <span style={{ color: 'rgba(110,198,255,0.7)', marginRight: 5 }}>›</span>
          {item.source === 'sec' && (
            <span style={{ color: '#bf5af2', fontWeight: 700, marginRight: 5 }}>SEC</span>
          )}
          {item.published && item.source !== 'web' && !Number.isNaN(Date.parse(item.published)) && (
            <span style={{ color: 'var(--muted)', marginRight: 5 }}>
              {new Date(item.published).toLocaleString([], { weekday: 'short', hour: '2-digit', minute: '2-digit' })}
            </span>
          )}
          {item.title}
        </a>
      ))}
    </div>
  )
}

// ── AI Research Note (research only — not a trade signal) ─────────────────

const CATALYST_LABEL = {
  earnings: 'Earnings', guidance: 'Guidance', fda_regulatory: 'FDA / regulatory',
  contract_partnership: 'Contract / partnership', m_and_a: 'M&A', analyst_action: 'Analyst action',
  offering_dilution: 'Offering / dilution', product: 'Product', management_change: 'Management change',
  legal: 'Legal', sector_or_market: 'Sector / market move', other: 'Other', none_found: 'No catalyst found',
}

function ResearchNote({ note }) {
  if (!note || note.status === 'disabled' || note.status === 'missing') return null
  const box = {
    marginTop: 10, padding: '8px 10px', borderRadius: 6, fontSize: 12, lineHeight: 1.45,
    background: 'rgba(110,198,255,0.05)', border: '1px solid rgba(110,198,255,0.18)',
  }
  const label = <span style={{ fontSize: 10, fontWeight: 700, color: '#6ec6ff', marginRight: 6 }}>AI RESEARCH</span>
  if (note.status === 'pending') return <div style={box}>{label}<span style={{ color: 'var(--muted)' }}>reading headlines and filings…</span></div>
  if (note.status === 'no_sources') return <div style={box}>{label}<span style={{ color: 'var(--muted)' }}>{note.summary}</span></div>
  if (note.status === 'limit') return <div style={box}>{label}<span style={{ color: 'var(--muted)' }}>{note.reason}</span></div>
  if (note.status === 'error') return <div style={box}>{label}<span style={{ color: 'var(--muted)' }}>unavailable right now</span></div>
  return (
    <div style={box} onClick={e => e.stopPropagation()}>
      <div style={{ display: 'flex', alignItems: 'center', gap: 6, flexWrap: 'wrap', marginBottom: 4 }}>
        {label}
        <span style={{ fontWeight: 700, color: '#fff' }}>{CATALYST_LABEL[note.catalyst_type] || note.catalyst_type}</span>
        <span style={{ fontSize: 10, padding: '1px 6px', borderRadius: 4,
          color: note.catalyst_confirmed ? '#30d158' : '#ffb340',
          border: `1px solid ${note.catalyst_confirmed ? '#30d158' : '#ffb340'}` }}>
          {note.catalyst_confirmed ? 'confirmed by source' : 'unconfirmed'}
        </span>
        {(note.risk_flags || []).map(f => (
          <span key={f} style={{ fontSize: 10, padding: '1px 6px', borderRadius: 4, color: 'var(--red)', border: '1px solid var(--red)' }}>
            {f.replace(/_/g, ' ')}
          </span>
        ))}
      </div>
      <div style={{ color: 'rgba(255,255,255,0.85)' }}>
        {note.summary}
        {(note.sources || []).map(src => (
          <a key={src.id} href={src.url} target="_blank" rel="noopener noreferrer" title={src.title}
            style={{ color: '#6ec6ff', marginLeft: 4, textDecoration: 'none' }}>[{src.id}]</a>
        ))}
      </div>
      {note.open_questions && <div style={{ color: 'var(--muted)', marginTop: 3 }}>To check: {note.open_questions}</div>}
    </div>
  )
}

// ── Pick Card ──────────────────────────────────────────────────────────────

function PickCard({ pick, rank, plan, planLoading, expanded, onExpand }) {
  const tierColor = TIER_COLOR[pick.tier] || '#6ec6ff'
  const tierBg    = TIER_BG[pick.tier]    || 'rgba(255,255,255,0.05)'

  return (
    <div style={{
      border: expanded ? `2px solid ${tierColor}` : '1px solid rgba(255,255,255,0.1)',
      borderRadius: 10,
      background: expanded ? tierBg : 'rgba(255,255,255,0.03)',
      transition: 'all 0.15s',
      overflow: 'hidden',
    }}>
      {/* Card header — always visible */}
      <div
        onClick={onExpand}
        style={{ padding: '14px 16px', cursor: 'pointer', userSelect: 'none' }}
      >
        <div style={{ display: 'flex', alignItems: 'center', gap: 8, marginBottom: 8 }}>
          <span style={{ fontSize: 16, fontWeight: 700, color: '#fff' }}>#{rank} {pick.symbol}</span>
          {pick.tier && (
            <span style={{
              fontSize: 10, fontWeight: 700, padding: '2px 6px', borderRadius: 4,
              background: tierBg, color: tierColor, border: `1px solid ${tierColor}`,
            }}>
              TIER {pick.tier}
            </span>
          )}
          {(pick.sources || []).filter(s => s !== 'watchlist').map(s => (
            <span key={s} style={{ fontSize: 10, padding: '2px 6px', borderRadius: 4,
              color: 'rgba(255,255,255,0.6)', border: '1px solid rgba(255,255,255,0.2)' }}>
              {s.toUpperCase()}
            </span>
          ))}
          {(pick.catalysts || []).map(c => {
            // SEC-filed catalysts are verified; headline keyword tags are not
            const verified = (pick.verified_catalysts || []).includes(c)
            return (
              <span key={c}
                title={verified ? 'From an SEC 8-K/6-K filing' : 'Keyword tag from a headline (unverified)'}
                style={{ fontSize: 10, fontWeight: 700, padding: '2px 6px', borderRadius: 4,
                  color: verified ? '#fff' : '#bf5af2', border: '1px solid #bf5af2',
                  background: verified ? 'rgba(191,90,242,0.35)' : 'transparent' }}>
                {verified ? '✓ ' : ''}{c.toUpperCase()}
              </span>
            )
          })}
          {STATE_STYLE[pick.status] && (
            <span title="Describes the chart. The backtest found no proven edge in trading these states."
              style={{ fontSize: 10, fontWeight: 700, padding: '2px 6px', borderRadius: 4,
                color: STATE_STYLE[pick.status].color, border: `1px solid ${STATE_STYLE[pick.status].color}` }}>
              {STATE_STYLE[pick.status].label}
              {pick.setup?.direction ? (pick.setup.direction === 'short' ? ' ▼' : ' ▲') : ''}
            </span>
          )}
          {pick.earnings_within_3d && (
            <span style={{ fontSize: 10, fontWeight: 700, padding: '2px 6px', borderRadius: 4,
              color: 'var(--yellow)', border: '1px solid var(--yellow)' }}>EARNINGS ≤3D</span>
          )}
          <span style={{ marginLeft: 'auto', color: 'var(--muted)', fontSize: 13 }}>
            {expanded ? '▲' : '▼ Trade Plan'}
          </span>
        </div>

        <div style={{ display: 'flex', gap: 20, flexWrap: 'wrap' }}>
          <div>
            <span style={{ fontSize: 17, fontWeight: 700, color: '#fff' }}>${fmt(pick.price)}</span>
            <span style={{ fontSize: 11, color: 'var(--muted)', marginLeft: 4 }}>last</span>
          </div>
          <div>
            <span style={{ fontSize: 17, fontWeight: 700, color: 'var(--yellow)' }}>${fmt(pick.atr)}</span>
            <span style={{ fontSize: 11, color: 'var(--muted)', marginLeft: 4 }}>ATR</span>
          </div>
          {pick.rvol == null ? (
            <div>
              <span style={{ fontSize: 17, fontWeight: 700, color: '#6ec6ff' }}>{fmtPct(pick.gap_pct)}</span>
              <span style={{ fontSize: 11, color: 'var(--muted)', marginLeft: 4 }}>
                gap · {fmt(pick.rank_value, 1)}× ATR
              </span>
            </div>
          ) : (
          <div style={{ display: 'flex', alignItems: 'center', gap: 6, flex: 1, minWidth: 120 }}>
            <span style={{ fontSize: 11, color: 'var(--muted)' }}>RVOL</span>
            <div style={{ flex: 1, height: 4, background: 'rgba(255,255,255,0.08)', borderRadius: 2 }}>
              <div style={{
                width: `${Math.min((pick.rvol / 3) * 100, 100)}%`, height: '100%', borderRadius: 2,
                background: pick.rvol >= 2 ? 'var(--green)' : pick.rvol >= 1 ? 'var(--yellow)' : 'var(--muted)',
              }} />
            </div>
            <span style={{ fontSize: 12, fontWeight: 600, minWidth: 30, color: pick.rvol >= 2 ? 'var(--green)' : 'var(--yellow)' }}>
              {fmt(pick.rvol, 1)}x
            </span>
          </div>
          )}
        </div>

        {pick.setup?.reason && (
          <div style={{ marginTop: 8, fontSize: 12,
            color: pick.status === 'setup_detected' ? '#ffb340' : 'var(--muted)' }}>
            {pick.setup.setup ? `${SETUP_NAME[pick.setup.setup]}: ` : ''}{pick.setup.reason}
            {pick.setup.bar && <span style={{ color: 'var(--muted)' }}> · as of the {pick.setup.bar} bar</span>}
          </div>
        )}

        <ResearchNote note={pick.research} />

        <NewsStrip news={[...(pick.filings || []), ...(pick.news || [])]} />
      </div>

      {/* Expanded trade plan */}
      {expanded && (
        <div style={{ padding: '0 16px 16px' }}>
          <TradePlan plan={plan} loading={planLoading} />
        </div>
      )}
    </div>
  )
}

// ── Main Component ─────────────────────────────────────────────────────────

export default function DailyPicks() {
  const [data, setData]           = useState(null)
  const [loading, setLoading]     = useState(false)
  const [error, setError]         = useState(null)
  const [maxPrice, setMaxPrice]   = useState(150)
  const [maxPicks, setMaxPicks]   = useState(5)
  const [lastFetch, setLastFetch] = useState(null)
  const [copied, setCopied]       = useState(false)

  const [expandedSym, setExpandedSym]   = useState(null)

  const fetchPicks = useCallback(async () => {
    setLoading(true)
    setError(null)
    try {
      const r = await window.fetch(`/picks/daily?max_price=${maxPrice}&max_picks=${maxPicks}`)
      if (!r.ok) throw new Error(`HTTP ${r.status}`)
      const d = await r.json()
      setData(d)
      setLastFetch(new Date())
    } catch (e) {
      setError(e.message)
    } finally {
      setLoading(false)
    }
  }, [maxPrice, maxPicks])

  useEffect(() => { fetchPicks() }, [fetchPicks])

  // Research notes are written in the background; poll only the pending ones
  useEffect(() => {
    const pending = [...(data?.setups || []), ...(data?.watchlist || [])]
      .filter(p => p.research?.status === 'pending').map(p => p.symbol)
    if (!pending.length) return
    const t = setTimeout(async () => {
      try {
        const r = await window.fetch(`/picks/research?symbols=${pending.join(',')}`)
        if (!r.ok) return
        const { notes, usage } = await r.json()
        const patch = p => (notes[p.symbol] && notes[p.symbol].status !== 'missing' ? { ...p, research: notes[p.symbol] } : p)
        setData(d => d && ({
          ...d, research: usage,
          setups: (d.setups || []).map(patch), watchlist: (d.watchlist || []).map(patch),
          picks: (d.picks || []).map(patch),
        }))
      } catch { /* retry on next data change */ }
    }, 3000)
    return () => clearTimeout(t)
  }, [data])

  function toggleExpand(sym) {
    setExpandedSym(prev => prev === sym ? null : sym)
  }

  function copySymbols() {
    const syms = (data?.picks || []).map(p => p.symbol).join(' ')
    navigator.clipboard.writeText(syms).then(() => {
      setCopied(true)
      setTimeout(() => setCopied(false), 2000)
    })
  }

  return (
    <div style={{ maxWidth: 860, margin: '0 auto', padding: '24px 16px' }}>

      {/* Header */}
      <div style={{ display: 'flex', alignItems: 'flex-start', justifyContent: 'space-between', marginBottom: 20, flexWrap: 'wrap', gap: 12 }}>
        <div>
          <div style={{ fontSize: 22, fontWeight: 700, color: '#fff' }}>Daily Pick</div>
          <div style={{ fontSize: 13, color: 'var(--muted)', marginTop: 4 }}>
            Today's in-play stocks · tap any card to see the full entry plan
          </div>
        </div>
        <div style={{ display: 'flex', gap: 8, alignItems: 'center', flexWrap: 'wrap' }}>
          <div style={{ display: 'flex', alignItems: 'center', gap: 6, fontSize: 13 }}>
            <span style={{ color: 'var(--muted)' }}>Max $</span>
            <input
              type="number" value={maxPrice} min={10} max={1000} step={10}
              onChange={e => setMaxPrice(Number(e.target.value))}
              style={{ width: 64, textAlign: 'center' }}
            />
          </div>
          <div style={{ display: 'flex', alignItems: 'center', gap: 6, fontSize: 13 }}>
            <span style={{ color: 'var(--muted)' }}>Top</span>
            <select value={maxPicks} onChange={e => setMaxPicks(Number(e.target.value))}
              style={{ padding: '4px 8px', borderRadius: 6, background: 'var(--surface)', color: '#fff', border: '1px solid rgba(255,255,255,0.15)' }}>
              {[3,4,5,6,7].map(n => <option key={n} value={n}>{n}</option>)}
            </select>
          </div>
          <button onClick={fetchPicks} disabled={loading} className="ap-btn" style={{ padding: '6px 14px', fontSize: 13 }}>
            {loading ? '…' : '↻ Refresh'}
          </button>
          {lastFetch && (
            <span style={{ fontSize: 11, color: 'var(--muted)' }}>
              {lastFetch.toLocaleTimeString([], { hour: '2-digit', minute: '2-digit' })}
            </span>
          )}
        </div>
      </div>

      {error && (
        <div style={{ padding: 12, background: 'rgba(255,80,80,0.1)', border: '1px solid var(--red)', borderRadius: 8, color: 'var(--red)', marginBottom: 16 }}>
          {error}
        </div>
      )}

      {/* Tier legend */}
      <div style={{ display: 'flex', gap: 14, marginBottom: 14, flexWrap: 'wrap', alignItems: 'center' }}>
        {Object.entries(TIER_COLOR).map(([t, c]) => (
          <div key={t} style={{ display: 'flex', alignItems: 'center', gap: 5, fontSize: 12 }}>
            <div style={{ width: 8, height: 8, borderRadius: '50%', background: c }} />
            <span style={{ color: 'var(--muted)' }}>
              <strong style={{ color: c }}>Tier {t}</strong> — priority {({S:1,A:2,B:3,C:4})[t]}
            </span>
          </div>
        ))}
        {data && (
          <span style={{ marginLeft: 'auto', fontSize: 12, color: 'var(--muted)' }}>
            Ranked by {data.rank_basis || 'activity'} · tier breaks ties · {data.excluded_count} excluded
          </span>
        )}
      </div>

      {loading && !data && (
        <div style={{ textAlign: 'center', color: 'var(--muted)', padding: 40 }}>Ranking stocks…</div>
      )}

      {/* Pick cards — stacked, each expands to show trade plan */}
      {data && (
        <>
          {data.universe && (
            <div style={{ fontSize: 12, color: 'var(--muted)', marginBottom: 10 }}>
              Universe: <strong style={{ color: '#fff' }}>
                {({ alpaca: 'Alpaca screener', yahoo: 'Yahoo screener', watchlist: 'fixed watchlist' })[data.universe.source]}
              </strong>
              {data.universe.as_of && (
                <> as of {new Date(data.universe.as_of).toLocaleTimeString([], { hour: '2-digit', minute: '2-digit' })}
                  {data.universe.age_seconds != null && <> ({Math.round(data.universe.age_seconds / 60)} min old)</>}
                </>
              )}
              {' · '}{data.universe.discovered} found → {data.universe.candidates} candidates → {data.pick_count} picks
              {data.news_sources && (
                <> · news: {[data.news_sources.filings && 'SEC filings', ...(data.news_sources.headlines || [])]
                  .filter(Boolean).join(' + ') || 'none'}</>
              )}
              {data.snapshot_at && (
                <> · snapshot {new Date(data.snapshot_at).toLocaleTimeString([], { hour: '2-digit', minute: '2-digit', second: '2-digit' })}</>
              )}
              {data.universe.stale && (
                <div style={{ color: 'var(--yellow)', marginTop: 4 }}>
                  Screener data is over 20 minutes old — discovery may be missing new movers.
                </div>
              )}
              {data.universe.note && (
                <div style={{ color: 'var(--yellow)', marginTop: 4 }}>{data.universe.note}</div>
              )}
              {(data.warnings || []).map(w => (
                <div key={w} style={{ color: 'var(--yellow)', marginTop: 4 }}>{w}</div>
              ))}
              {data.news_sources?.filings_unavailable && (
                <div style={{ marginTop: 4 }}>SEC filings off: {data.news_sources.filings_unavailable}</div>
              )}
              {data.research && (
                <div style={{ marginTop: 4 }}>
                  {data.research.enabled
                    ? `AI research (research only, not a trade signal): ${data.research.calls_today}/${data.research.max_calls} notes today · ~$${data.research.est_cost_today.toFixed(3)}`
                    : `AI research off: ${data.research.disabled_reason}`}
                </div>
              )}
            </div>
          )}
          {data.phase === 'premarket' && (
            <div style={{ padding: '10px 14px', marginBottom: 12, borderRadius: 8, fontSize: 13,
              background: 'rgba(110,198,255,0.08)', border: '1px solid rgba(110,198,255,0.35)', color: '#6ec6ff' }}>
              Pre-market watchlist — ranked by overnight gap vs ATR. No setups exist until the open.
            </div>
          )}
          {data.picks.length === 0 && (
            <div style={{ padding: 16, marginBottom: 12, borderRadius: 8, fontSize: 13, color: 'var(--muted)',
              background: 'rgba(255,255,255,0.03)', border: '1px solid rgba(255,255,255,0.1)' }}>
              No stocks meet today's criteria. That's a valid answer — see the excluded list for why.
            </div>
          )}
          {[
            { key: 'setups', title: 'Setups detected', sub: 'chart setups on today\'s 5-min bars, ranked by RVOL',
              items: data.setups || [] },
            { key: 'watchlist', title: 'Watchlist', sub: `ranked by ${data.rank_basis || 'activity'}`,
              items: data.watchlist || [] },
          ].filter(sec => sec.items.length > 0 || sec.key === 'setups').map(sec => (
            <div key={sec.key} style={{ marginBottom: 16 }}>
              <div style={{ fontSize: 13, color: '#fff', fontWeight: 700, margin: '4px 0 8px' }}>
                {sec.title} <span style={{ color: 'var(--muted)', fontWeight: 400 }}>({sec.items.length}) · {sec.sub}</span>
              </div>
              {sec.items.length === 0 && (
                <div style={{ fontSize: 12, color: 'var(--muted)', marginBottom: 8 }}>
                  {data.phase === 'open' ? 'No setup detected right now.' : 'Setups are only detected during market hours.'}
                </div>
              )}
              <div style={{ display: 'flex', flexDirection: 'column', gap: 10 }}>
                {sec.items.map((pick, i) => (
                  <PickCard
                    key={pick.symbol}
                    pick={pick}
                    rank={i + 1}
                    plan={pick.plan}
                    planLoading={false}
                    expanded={expandedSym === pick.symbol}
                    onExpand={() => toggleExpand(pick.symbol)}
                  />
                ))}
              </div>
            </div>
          ))}

          {/* Copy bar */}
          <div style={{
            display: 'flex', alignItems: 'center', gap: 12, flexWrap: 'wrap',
            padding: '12px 16px', background: 'rgba(255,255,255,0.04)',
            border: '1px solid rgba(255,255,255,0.1)', borderRadius: 10,
          }}>
            <div style={{ flex: 1, fontSize: 13 }}>
              <span style={{ color: 'var(--muted)' }}>Today: </span>
              {data.picks.map(p => {
                const c = (p.tier && TIER_COLOR[p.tier]) || '#fff'
                return <span key={p.symbol} style={{ marginRight: 10, fontWeight: 700, color: c }}>{p.symbol}</span>
              })}
            </div>
            <button onClick={copySymbols} className="ap-btn" style={{ fontSize: 13, padding: '7px 14px' }}>
              {copied ? '✓ Copied!' : '📋 Copy to AutoPilot'}
            </button>
          </div>

          {/* Excluded */}
          {data.excluded.length > 0 && (
            <details style={{ marginTop: 16 }}>
              <summary style={{ cursor: 'pointer', color: 'var(--muted)', fontSize: 13 }}>
                {data.excluded.length} stocks excluded
              </summary>
              <div style={{ display: 'flex', flexWrap: 'wrap', gap: 8, marginTop: 10 }}>
                {data.excluded.map(e => (
                  <div key={e.symbol} style={{
                    fontSize: 12, padding: '3px 8px', borderRadius: 5,
                    background: 'rgba(255,255,255,0.05)', color: 'var(--muted)',
                  }}>
                    <strong style={{ color: 'rgba(255,255,255,0.4)' }}>{e.symbol}</strong>
                    <span style={{ marginLeft: 4 }}>{e.reason}</span>
                  </div>
                ))}
              </div>
            </details>
          )}
        </>
      )}
    </div>
  )
}
