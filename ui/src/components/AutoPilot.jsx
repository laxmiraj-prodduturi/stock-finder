import { useEffect, useRef, useState } from 'react'
import { useAutoTrader } from '../hooks/useAutoTrader'

// ── Formatters ─────────────────────────────────────────────────────────────

function fmt(n, d = 2) {
  const v = Number(n)
  return Number.isFinite(v) ? v.toFixed(d) : '—'
}

function fmtMoney(n, sign = true) {
  const v = Number(n)
  if (!Number.isFinite(v)) return '—'
  const abs = Math.abs(v).toFixed(2)
  const prefix = sign && v > 0 ? '+$' : v < 0 ? '−$' : '$'
  return prefix + abs
}

function fmtTime(iso) {
  if (!iso) return '—'
  try { return new Date(iso).toLocaleTimeString([], { hour: '2-digit', minute: '2-digit', second: '2-digit' }) }
  catch { return iso }
}

function plColor(n) {
  const v = Number(n)
  if (!Number.isFinite(v) || v === 0) return 'inherit'
  return v > 0 ? 'var(--green)' : 'var(--red)'
}

function eventLabel(evt) {
  const type = evt.event_type || ''
  if (type === 'auto_entry_order')    return evt.status === 'accepted' ? '▶ ENTRY'  : '✗ ENTRY FAIL'
  if (type === 'auto_entry_filled')   return '✓ FILLED'
  if (type === 'auto_entry_rejected') return '⊘ REJECTED'
  if (type === 'auto_entry_timeout')  return '⏱ TIMEOUT'
  if (type === 'auto_trail_exit')     return evt.status === 'accepted' ? '◀ TRAIL EXIT' : '✗ TRAIL FAIL'
  if (type === 'auto_flat_market')    return '■ FLAT MKT'
  if (type === 'auto_flat_cancel')    return '✕ FLAT CANCEL'
  if (type === 'auto_session_flat')   return '■ SESSION FLAT'
  if (type === 'auto_session')        return evt.status === 'started' ? '▷ SESSION START' : evt.status === 'cleanup' ? '🧹 CLEANUP' : '□ SESSION STOP'
  if (type === 'auto_scan_cycle') {
    if (evt.status === 'waiting')   return '⏳ ORB WAIT'
    if (evt.status === 'skipped')   return '⏸ SCAN SKIP'
    const p = evt.payload || {}
    return `↺ SCAN ${p.scanned || 0} sym · ${p.candidates || 0} setups · ${p.no_setup || 0} no-setup`
  }
  if (type === 'auto_cooldown')       return '🧊 COOLDOWN'
  if (type === 'kill_switch')         return evt.status === 'enabled' ? '🔴 KILL ON' : '🟢 KILL OFF'
  return type.replace(/_/g, ' ').toUpperCase()
}

function eventColor(evt) {
  const type = evt.event_type || ''
  if (type.includes('fail') || evt.status === 'failed' || evt.status === 'rejected') return 'var(--red)'
  if (type === 'auto_entry_order'  && evt.status === 'accepted') return 'var(--blue)'
  if (type === 'auto_entry_filled' && evt.status === 'filled')   return 'var(--blue)'
  if (type === 'auto_trail_exit'   && evt.status === 'accepted') return 'var(--green)'
  if (type === 'auto_cooldown')    return 'var(--muted)'
  if (type === 'auto_scan_cycle') {
    if (evt.status === 'waiting') return 'var(--muted)'
    const p = evt.payload || {}
    if (p.candidates > 0) return 'var(--blue)'
    return 'var(--muted)'
  }
  if (type.includes('flat'))   return 'var(--yellow)'
  if (type.includes('session')) return 'var(--muted)'
  if (type.includes('timeout')) return 'var(--yellow)'
  return 'var(--text)'
}

// ── Sub-components ─────────────────────────────────────────────────────────

function StatusDot({ running }) {
  return (
    <span className={`ap-dot ${running ? 'ap-dot--live' : 'ap-dot--off'}`}>
      {running ? '●' : '○'}
    </span>
  )
}

function RiskBar({ value, max, color }) {
  const pct = Math.min(Math.max((value / max) * 100, 0), 100)
  return (
    <div className="ap-bar-track">
      <div className="ap-bar-fill" style={{ width: `${pct}%`, background: color }} />
    </div>
  )
}

function RiskGauges({ risk, onKillToggle }) {
  const { kill_switch, daily_pnl, daily_loss_remaining, trades_today, trades_remaining, config } = risk
  const maxLoss    = config?.max_daily_loss    || 300
  const maxTrades  = config?.max_trades_per_day || 20
  const lossUsed   = maxLoss - daily_loss_remaining
  const lossColor  = lossUsed > maxLoss * 0.7 ? 'var(--red)' : lossUsed > maxLoss * 0.4 ? 'var(--yellow)' : 'var(--green)'
  const tradeColor = trades_today >= maxTrades * 0.8 ? 'var(--red)' : 'var(--green)'
  const pnlColor   = plColor(daily_pnl)

  return (
    <div className="ap-gauges">
      <div className="ap-gauge-card">
        <div className="ap-gauge-label">Today&apos;s P&amp;L</div>
        <div className="ap-gauge-value" style={{ color: pnlColor }}>{fmtMoney(daily_pnl)}</div>
      </div>

      <div className="ap-gauge-card ap-gauge-card--wide">
        <div className="ap-gauge-label">Daily Loss Budget</div>
        <div className="ap-gauge-bar-row">
          <span className="ap-gauge-value" style={{ color: lossColor }}>{fmtMoney(lossUsed)} used</span>
          <span className="ap-gauge-sub">of ${maxLoss}</span>
        </div>
        <RiskBar value={lossUsed} max={maxLoss} color={lossColor} />
        <div className="ap-gauge-sub" style={{ marginTop: 4 }}>${fmt(daily_loss_remaining)} remaining</div>
      </div>

      <div className="ap-gauge-card ap-gauge-card--wide">
        <div className="ap-gauge-label">Trades Today</div>
        <div className="ap-gauge-bar-row">
          <span className="ap-gauge-value" style={{ color: tradeColor }}>{trades_today} done</span>
          <span className="ap-gauge-sub">of {maxTrades}</span>
        </div>
        <RiskBar value={trades_today} max={maxTrades} color={tradeColor} />
        <div className="ap-gauge-sub" style={{ marginTop: 4 }}>{trades_remaining} remaining</div>
      </div>

      <div className="ap-gauge-card">
        <div className="ap-gauge-label">Kill Switch</div>
        <button
          className={`ap-kill-btn ${kill_switch?.enabled ? 'ap-kill-btn--on' : 'ap-kill-btn--off'}`}
          onClick={() => onKillToggle(!kill_switch?.enabled)}
          title={kill_switch?.enabled ? `Active: ${kill_switch.reason || 'manual halt'}` : 'Click to halt all trading'}
        >
          {kill_switch?.enabled ? '🔴 HALT ACTIVE' : '🟢 TRADING OK'}
        </button>
        {kill_switch?.enabled && kill_switch.reason && (
          <div className="ap-gauge-sub" style={{ color: 'var(--red)', marginTop: 4 }}>{kill_switch.reason}</div>
        )}
      </div>
    </div>
  )
}

function PositionsTable({ positions, label, emptyMsg, trailingStops = {} }) {
  if (!positions.length) {
    return (
      <div className="ap-section">
        <div className="ap-section-title">{label}</div>
        <div className="ap-empty">{emptyMsg}</div>
      </div>
    )
  }
  return (
    <div className="ap-section">
      <div className="ap-section-title">{label} <span className="ap-badge">{positions.length}</span></div>
      <div className="ap-table-wrap">
        <table className="ap-table">
          <thead>
            <tr>
              <th>Symbol</th>
              <th>Side</th>
              <th>Qty</th>
              <th>Entry</th>
              <th>Watermark</th>
              <th>Trail Stop</th>
              <th>Est. P&L</th>
              <th>Status</th>
              <th>Time</th>
            </tr>
          </thead>
          <tbody>
            {positions.map(p => {
              const ts = trailingStops[p.symbol]
              const watermark = ts ? ts.watermark : null
              const stopLevel = ts ? ts.stop_level : p.stop_price
              const estPnl = ts ? ts.est_pnl : null
              return (
                <tr key={p.id}>
                  <td className="ap-sym">{p.symbol}</td>
                  <td>
                    <span className={`ap-side-pill ${p.side === 'buy' ? 'ap-side-pill--long' : 'ap-side-pill--short'}`}>
                      {p.side === 'buy' ? 'LONG' : 'SHORT'}
                    </span>
                  </td>
                  <td>{p.quantity}</td>
                  <td className="ap-mono">{p.fill_price ? `$${fmt(p.fill_price)}` : '—'}</td>
                  <td className="ap-mono" style={{ color: 'var(--green)' }}>
                    {watermark ? `$${fmt(watermark)}` : '—'}
                  </td>
                  <td className="ap-mono" style={{ color: 'var(--red)' }}>
                    {stopLevel ? `$${fmt(stopLevel)}` : '—'}
                  </td>
                  <td className="ap-mono">
                    {estPnl != null
                      ? <span style={{ color: plColor(estPnl) }}>{fmtMoney(estPnl)}</span>
                      : '—'
                    }
                  </td>
                  <td>
                    <span className={`ap-status-pill ap-status-pill--${p.status}`}>{p.status.replace('_', ' ')}</span>
                  </td>
                  <td className="ap-time">{fmtTime(p.created_at)}</td>
                </tr>
              )
            })}
          </tbody>
        </table>
      </div>
    </div>
  )
}

function JournalFeed({ events }) {
  const feedRef = useRef(null)
  const [pinned, setPinned] = useState(true)

  useEffect(() => {
    if (pinned && feedRef.current) {
      feedRef.current.scrollTop = 0
    }
  }, [events, pinned])

  const autoEvents = events.filter(e => {
    const t = e.event_type || ''
    // Collapse consecutive identical scan cycles — keep only the most recent
    if (t === 'auto_scan_cycle') return true
    return t.startsWith('auto_') || t === 'kill_switch'
  })

  return (
    <div className="ap-section">
      <div className="ap-section-title" style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center' }}>
        <span>Live Activity</span>
        <label className="ap-pin-label">
          <input type="checkbox" checked={pinned} onChange={e => setPinned(e.target.checked)} />
          {' '}auto-scroll
        </label>
      </div>
      <div className="ap-feed" ref={feedRef}>
        {autoEvents.length === 0 && (
          <div className="ap-feed-empty">No activity yet — events appear here as trades occur.</div>
        )}
        {autoEvents.map(evt => (
          <div key={evt.id} className="ap-feed-row">
            <span className="ap-feed-time">{fmtTime(evt.created_at)}</span>
            <span className="ap-feed-label" style={{ color: eventColor(evt) }}>{eventLabel(evt)}</span>
            {evt.symbol && <span className="ap-feed-sym">{evt.symbol}</span>}
            {evt.price  && <span className="ap-feed-price">@ ${fmt(evt.price)}</span>}
            {evt.quantity && <span className="ap-feed-qty">x{evt.quantity}</span>}
            {evt.reasons && Array.isArray(evt.reasons) && evt.reasons.length > 0 && (
              <span className="ap-feed-reason">{evt.reasons[0]}</span>
            )}
            {evt.order_id && <span className="ap-feed-oid">#{evt.order_id}</span>}
          </div>
        ))}
      </div>
    </div>
  )
}

function StartForm({ onStart, loading }) {
  const [form, setForm] = useState({
    strategy: 'scalp',
    risk_dollars: 50,
    last_entry: '15:00',
    symbols: '',
    quantity: 100,
    min_scalp_score: 70,
    scan_interval: 30,
    session_start: '09:30',
    session_end: '15:55',
    paper_mode: true,
    min_rvol: 0.5,
    min_atr: 1.0,
    trail_amount: 0.40,
    lunch_pause: false,
    loss_cooldown_minutes: 10,
  })

  function set(key, val) { setForm(f => ({ ...f, [key]: val })) }

  function handleSubmit(e) {
    e.preventDefault()
    const picks = form.strategy === 'daily_picks'
    const symbols = form.symbols
      .split(/[\s,]+/)
      .map(s => s.trim().toUpperCase())
      .filter(Boolean)
    if (!picks && !symbols.length) return alert('Enter at least one symbol')
    if (picks && !form.paper_mode) return alert('Daily Picks strategy is paper-only until it passes forward testing')
    onStart({
      strategy: form.strategy,
      risk_dollars: Number(form.risk_dollars),
      last_entry: form.last_entry,
      symbols: picks ? null : symbols,
      quantity: Number(form.quantity),
      min_scalp_score: Number(form.min_scalp_score),
      scan_interval: Number(form.scan_interval),
      session_start: form.session_start,
      session_end: form.session_end,
      paper_mode: form.paper_mode,
      min_rvol: Number(form.min_rvol),
      min_atr: Number(form.min_atr),
      trail_amount: Number(form.trail_amount),
      lunch_pause: form.lunch_pause,
      loss_cooldown_minutes: Number(form.loss_cooldown_minutes),
    })
  }

  return (
    <form className="ap-start-form" onSubmit={handleSubmit}>
      <div className="ap-start-title">Configure AutoPilot Session</div>
      <div className="ap-start-subtitle">
        Trailing stop exits — trail amount sets how far below the watermark the stop follows. Initial stop loss set via AUTO_STOP_LOSS env var.
      </div>

      <div className="ap-paper-toggle-row">
        <label className="ap-paper-toggle">
          <input
            type="checkbox"
            checked={form.paper_mode}
            onChange={e => set('paper_mode', e.target.checked)}
          />
          <span className="ap-paper-toggle-track">
            <span className="ap-paper-toggle-knob" />
          </span>
          <span className="ap-paper-toggle-label">
            {form.paper_mode
              ? <><strong style={{ color: 'var(--yellow)' }}>Paper Mode</strong> — simulated trades, no real orders</>
              : <><strong style={{ color: 'var(--red)' }}>Live Mode</strong> — REAL orders will be placed</>
            }
          </span>
        </label>
        {!form.paper_mode && (
          <span className="ap-live-warning">⚠ Real money at risk — confirm before starting</span>
        )}
      </div>

      <div className="form-row" style={{ marginTop: 16 }}>
        <div className="form-group" style={{ minWidth: 200 }}>
          <label>Strategy</label>
          <select value={form.strategy} onChange={e => set('strategy', e.target.value)}>
            <option value="scalp">Scalp (fixed symbol list)</option>
            <option value="daily_picks">Daily Picks setups (paper only)</option>
          </select>
        </div>
        {form.strategy === 'daily_picks' ? (
          <>
            <div className="form-group">
              <label>$ Risk per Trade</label>
              <input type="number" value={form.risk_dollars} min={1} max={5000}
                onChange={e => set('risk_dollars', e.target.value)} />
            </div>
            <div className="form-group">
              <label>No New Entries After (ET)</label>
              <input type="time" value={form.last_entry} onChange={e => set('last_entry', e.target.value)} />
            </div>
          </>
        ) : (
        <div className="form-group" style={{ flex: 2, minWidth: 240 }}>
          <label>Symbols (space or comma separated)</label>
          <input
            type="text"
            value={form.symbols}
            placeholder="SPY QQQ AAPL NVDA"
            onChange={e => set('symbols', e.target.value)}
          />
        </div>
        )}
        <div className="form-group">
          <label>Shares per Trade</label>
          <input type="number" value={form.quantity} min={1} max={1000} onChange={e => set('quantity', e.target.value)} />
        </div>
        <div className="form-group">
          <label>Min Scalp Score</label>
          <input type="number" value={form.min_scalp_score} min={50} max={100} step={5} onChange={e => set('min_scalp_score', e.target.value)} />
        </div>
      </div>

      <div className="form-row" style={{ marginTop: 12 }}>
        <div className="form-group">
          <label>Session Start (ET)</label>
          <input type="text" value={form.session_start} pattern="\d{2}:\d{2}" onChange={e => set('session_start', e.target.value)} />
        </div>
        <div className="form-group">
          <label>Session End (ET)</label>
          <input type="text" value={form.session_end} pattern="\d{2}:\d{2}" onChange={e => set('session_end', e.target.value)} />
        </div>
        <div className="form-group">
          <label>Scan Interval (sec)</label>
          <input type="number" value={form.scan_interval} min={10} max={300} onChange={e => set('scan_interval', e.target.value)} />
        </div>
        <div className="form-group">
          <label title="Relative Volume gate — lower for slow days (e.g. 0.3), higher for strict filtering (1.5)">Min RVOL</label>
          <input type="number" value={form.min_rvol} min={0.1} max={5} step={0.1} onChange={e => set('min_rvol', e.target.value)} />
        </div>
        <div className="form-group">
          <label title="Minimum ATR gate — stocks below this are too calm to scalp">Min ATR ($)</label>
          <input type="number" value={form.min_atr} min={0.1} max={20} step={0.1} onChange={e => set('min_atr', e.target.value)} />
        </div>
        <div className="form-group">
          <label title="Trailing amount: stop follows this far below the watermark">Trail Amount ($)</label>
          <input type="number" value={form.trail_amount} min={0.05} max={5} step={0.05} onChange={e => set('trail_amount', e.target.value)} />
        </div>
        <div className="form-group">
          <label title="Minutes to block re-entry on a symbol after a stop-out loss (0 = disabled)">Loss Cooldown (min)</label>
          <input type="number" value={form.loss_cooldown_minutes} min={0} max={120} step={5} onChange={e => set('loss_cooldown_minutes', e.target.value)} />
        </div>
      </div>

      <div className="form-row" style={{ marginTop: 8, alignItems: 'center' }}>
        <label className="ap-paper-toggle" style={{ gap: 8 }}>
          <input
            type="checkbox"
            checked={form.lunch_pause}
            onChange={e => set('lunch_pause', e.target.checked)}
          />
          <span className="ap-paper-toggle-track">
            <span className="ap-paper-toggle-knob" />
          </span>
          <span className="ap-paper-toggle-label" style={{ color: 'var(--muted)' }}>
            Pause new entries 11:30–13:30 ET (lunch chop)
          </span>
        </label>
        <div style={{ flex: 1 }} />
        <button
          type="submit"
          className={`ap-start-btn ${!form.paper_mode ? 'ap-start-btn--live' : ''}`}
          disabled={loading}
        >
          {loading ? 'Starting…' : form.paper_mode ? '▶ Start Paper Session' : '▶ Start LIVE Session'}
        </button>
      </div>
    </form>
  )
}

function MarketRegimePanel({ regime }) {
  if (!regime) return null

  const biasColor = {
    LONG:    'var(--green)',
    SHORT:   'var(--red)',
    NEUTRAL: 'var(--yellow)',
    FLAT:    'var(--red)',
  }[regime.bias] || 'var(--muted)'

  const vixColor = {
    calm:       'var(--green)',
    elevated:   'var(--yellow)',
    warning:    'var(--red)',
    stand_down: 'var(--red)',
    unknown:    'var(--muted)',
  }[regime.vix_regime] || 'var(--muted)'

  const orbColor = {
    long:      'var(--green)',
    short:     'var(--red)',
    inside:    'var(--yellow)',
    not_ready: 'var(--muted)',
    unknown:   'var(--muted)',
  }[regime.orb_bias] || 'var(--muted)'

  const emaColor = {
    rising:  'var(--green)',
    falling: 'var(--red)',
    flat:    'var(--muted)',
  }[regime.spy_ema_slope] || 'var(--muted)'

  const smaArrow = regime.spy_above_200sma === true ? '↑' : regime.spy_above_200sma === false ? '↓' : '—'
  const smaColor = regime.spy_above_200sma === true ? 'var(--green)' : regime.spy_above_200sma === false ? 'var(--red)' : 'var(--muted)'

  return (
    <div className="ap-regime">
      <div className="ap-regime-header">
        <span className="ap-regime-title">Market Regime</span>
        <span className="ap-regime-bias" style={{ color: biasColor, borderColor: biasColor }}>
          {regime.bias === 'LONG' ? '▲ LONG BIAS' :
           regime.bias === 'SHORT' ? '▼ SHORT BIAS' :
           regime.bias === 'FLAT' ? '⛔ STAND DOWN' :
           '◆ NEUTRAL'}
        </span>
        {regime.timestamp && (
          <span className="ap-regime-ts">as of {new Date(regime.timestamp).toLocaleTimeString([], { hour: '2-digit', minute: '2-digit' })}</span>
        )}
      </div>

      <div className="ap-regime-grid">
        <div className="ap-regime-card">
          <div className="ap-regime-card-label">SPY vs 200-day SMA</div>
          <div className="ap-regime-card-val" style={{ color: smaColor }}>
            {regime.spy_price ? `$${regime.spy_price}` : '—'}
            {' '}<span style={{ fontSize: 18 }}>{smaArrow}</span>
          </div>
          <div className="ap-regime-card-sub">
            SMA200 {regime.spy_sma200 ? `$${regime.spy_sma200}` : '—'}
          </div>
        </div>

        <div className="ap-regime-card">
          <div className="ap-regime-card-label">VIX</div>
          <div className="ap-regime-card-val" style={{ color: vixColor }}>
            {regime.vix != null ? regime.vix.toFixed(1) : '—'}
          </div>
          <div className="ap-regime-card-sub" style={{ color: vixColor }}>
            {regime.vix_regime.replace('_', ' ').toUpperCase()}
          </div>
        </div>

        <div className="ap-regime-card">
          <div className="ap-regime-card-label">30-min ORB</div>
          <div className="ap-regime-card-val" style={{ color: orbColor }}>
            {regime.orb_bias === 'long'      ? '▲ ABOVE HIGH' :
             regime.orb_bias === 'short'     ? '▼ BELOW LOW'  :
             regime.orb_bias === 'inside'    ? '◇ INSIDE'     :
             regime.orb_bias === 'not_ready' ? '⏳ BUILDING'  : '—'}
          </div>
          <div className="ap-regime-card-sub">
            {regime.orb_high && regime.orb_low
              ? `${regime.orb_low}–${regime.orb_high}`
              : 'awaiting data'}
          </div>
        </div>

        <div className="ap-regime-card">
          <div className="ap-regime-card-label">SPY Momentum</div>
          <div className="ap-regime-card-val" style={{ color: emaColor }}>
            {regime.spy_ema_slope === 'rising'  ? '↑ RISING'  :
             regime.spy_ema_slope === 'falling' ? '↓ FALLING' :
             regime.spy_ema_slope === 'flat'    ? '→ FLAT'    : '—'}
          </div>
          <div className="ap-regime-card-sub">EMA(30) slope</div>
        </div>
      </div>

      {regime.reasons && regime.reasons.length > 0 && (
        <div className="ap-regime-warnings">
          {regime.reasons.map((r, i) => (
            <div key={i} className="ap-regime-warning">⚠ {r}</div>
          ))}
        </div>
      )}
    </div>
  )
}

function PaperStats({ stats }) {
  if (!stats) return null
  const pnlColor = stats.realized_pnl > 0 ? 'var(--green)' : stats.realized_pnl < 0 ? 'var(--red)' : 'var(--muted)'
  const winRateColor = stats.win_rate >= 60 ? 'var(--green)' : stats.win_rate >= 40 ? 'var(--yellow)' : 'var(--red)'
  return (
    <div className="ap-paper-stats">
      <div className="ap-paper-stats-label">Paper Trading</div>
      <div className="ap-paper-stats-row">
        <div className="ap-paper-stat">
          <div className="ap-paper-stat-val" style={{ color: pnlColor }}>{fmtMoney(stats.realized_pnl)}</div>
          <div className="ap-paper-stat-key">Realized P&amp;L</div>
        </div>
        <div className="ap-paper-stat">
          <div className="ap-paper-stat-val" style={{ color: stats.win_rate != null ? winRateColor : 'var(--muted)' }}>
            {stats.win_rate != null ? `${stats.win_rate}%` : '—'}
          </div>
          <div className="ap-paper-stat-key">Win Rate</div>
        </div>
        <div className="ap-paper-stat">
          <div className="ap-paper-stat-val">
            <span style={{ color: 'var(--green)' }}>{stats.wins}W</span>
            {' / '}
            <span style={{ color: 'var(--red)' }}>{stats.losses}L</span>
          </div>
          <div className="ap-paper-stat-key">Wins / Losses</div>
        </div>
        <div className="ap-paper-stat">
          <div className="ap-paper-stat-val">{stats.open_positions}</div>
          <div className="ap-paper-stat-key">Open</div>
        </div>
        <div className="ap-paper-stat">
          <div className="ap-paper-stat-val">${fmt(stats.cash, 0)}</div>
          <div className="ap-paper-stat-key">Cash</div>
        </div>
      </div>
    </div>
  )
}

function AttentionPanel({ positions, onResolve }) {
  const [confirming, setConfirming] = useState(null)
  if (!positions?.length) return null
  return (
    <div className="ap-section" style={{ padding: '10px 16px', border: '1px solid var(--red)' }}>
      <div className="ap-section-title" style={{ marginBottom: 6, color: 'var(--red)' }}>
        Needs attention — new entries are halted
      </div>
      <div style={{ color: 'var(--muted)', fontSize: 12, marginBottom: 10 }}>
        AutoPilot could not confirm what happened to an order for these positions, so it will not send
        more orders for them. Check each one at the broker (still held? exit order working?), fix it
        there, then mark it resolved. Resolving sends no orders.
      </div>
      {positions.map(p => (
        <div key={p.entry_order_id} style={{
          display: 'flex', alignItems: 'center', gap: 10, flexWrap: 'wrap',
          padding: '6px 0', borderTop: '1px solid var(--border)', fontSize: 13,
        }}>
          <span style={{ fontWeight: 700 }}>{p.symbol}</span>
          <span style={{ color: 'var(--muted)' }}>
            {p.side} {p.filled_quantity || p.quantity}{p.fill_price ? ` @ ${p.fill_price}` : ''}
          </span>
          <span style={{ color: 'var(--red)', flex: 1, minWidth: 200 }}>{p.last_error || 'Unconfirmed order state'}</span>
          {confirming === p.entry_order_id ? (
            <>
              <button className="ap-btn ap-btn--danger" onClick={() => { setConfirming(null); onResolve(p.entry_order_id, 'resolved from UI') }}>
                Yes, handled at broker
              </button>
              <button className="ap-btn ap-btn--ghost" onClick={() => setConfirming(null)}>Cancel</button>
            </>
          ) : (
            <button className="ap-btn ap-btn--muted" onClick={() => setConfirming(p.entry_order_id)}>Mark resolved</button>
          )}
        </div>
      ))}
    </div>
  )
}

function CooldownPanel({ cooldowns, cooldownMinutes }) {
  const entries = Object.entries(cooldowns || {})
  if (!entries.length) return null
  return (
    <div className="ap-section" style={{ padding: '10px 16px' }}>
      <div className="ap-section-title" style={{ marginBottom: 8 }}>
        Loss Cooldowns
        <span style={{ color: 'var(--muted)', fontSize: 11, fontWeight: 'normal', marginLeft: 8 }}>
          ({cooldownMinutes} min after stop-out — re-entry blocked)
        </span>
      </div>
      <div style={{ display: 'flex', flexWrap: 'wrap', gap: 8 }}>
        {entries.map(([sym, cd]) => (
          <div key={sym} style={{
            display: 'flex', alignItems: 'center', gap: 6,
            background: 'rgba(255,80,80,0.08)', border: '1px solid var(--red)',
            borderRadius: 6, padding: '4px 10px', fontSize: 13,
          }}>
            <span style={{ color: 'var(--red)', fontWeight: 700 }}>{sym}</span>
            <span style={{ color: 'var(--muted)' }}>
              {cd.seconds_remaining >= 60
                ? `${Math.ceil(cd.seconds_remaining / 60)}m`
                : `${cd.seconds_remaining}s`}
            </span>
          </div>
        ))}
      </div>
    </div>
  )
}

function SessionHeader({ status, onStop, loading }) {
  const [confirmStop, setConfirmStop] = useState(false)
  const isPaper = status.paper_mode

  return (
    <div className="ap-header">
      <div className="ap-header-left">
        <StatusDot running={status.running} />
        <div>
          <div className="ap-header-status" style={{ display: 'flex', alignItems: 'center', gap: 8 }}>
            {status.running
              ? status.lunch_pause_active
                ? 'PAUSED — Lunch Chop (11:30–13:30 ET)'
                : status.within_session ? 'LIVE — Trading Active'
                : 'RUNNING — Outside Session Window'
              : status.eod_flattened ? 'SESSION ENDED — Positions Flattened'
              : 'STOPPED'}
            {isPaper && <span className="ap-paper-badge">PAPER</span>}
            {status.running && status.lunch_pause_active && (
              <span className="ap-paper-badge" style={{ background: 'var(--yellow)', color: '#000' }}>⏸ LUNCH</span>
            )}
          </div>
          {status.running && status.strategy === 'daily_picks' && (
            <div className="ap-header-config">
              Strategy: <strong>Daily Picks setups</strong> (same snapshot as the Daily Picks page) &nbsp;|&nbsp;
              Session {status.session_start}–{status.session_end} ET &nbsp;|&nbsp;
              fixed stop/target from each plan
              {status.last_picks_snapshot && (
                <div style={{ marginTop: 6 }}>
                  Last snapshot {status.last_picks_snapshot.snapshot_at?.slice(11, 19)} ({status.last_picks_snapshot.phase},
                  {' '}{status.last_picks_snapshot.universe}) · setups: {status.last_picks_snapshot.setups.join(', ') || 'none'}
                  {(status.last_picks_snapshot.decisions || []).map(d => (
                    <div key={d.symbol} style={{ color: d.decision === 'entered' ? 'var(--green)' : 'var(--muted)' }}>
                      {d.symbol}: {d.decision} — {(d.reasons || []).join('; ')}
                    </div>
                  ))}
                </div>
              )}
            </div>
          )}
          {status.running && status.strategy !== 'daily_picks' && (
            <div className="ap-header-config">
              {status.symbols?.join(' · ')} &nbsp;|&nbsp;
              Session {status.session_start}–{status.session_end} ET &nbsp;|&nbsp;
              Trail <span style={{ color: 'var(--yellow)' }}>${status.trail_amount}</span> &nbsp;·&nbsp;
              Stop <span style={{ color: 'var(--red)' }}>−${status.stop_loss}</span> &nbsp;|&nbsp;
              {status.quantity} shares &nbsp;|&nbsp;
              Score ≥ {status.min_scalp_score} &nbsp;|&nbsp;
              RVOL ≥ {status.min_rvol} &nbsp;|&nbsp;
              ATR ≥ ${status.min_atr} &nbsp;|&nbsp;
              {status.lunch_pause_enabled
                ? <span style={{ color: 'var(--muted)' }}>⏸ lunch pause on &nbsp;|&nbsp;</span>
                : null}
              <span title="Filters: price ≥ $10, vol ≥ 2M/day, no earnings ±3d, SI &lt; 15%, approved sectors only" style={{ color: 'var(--muted)', cursor: 'help' }}>
                🛡 5 filters active
              </span>
            </div>
          )}
        </div>
      </div>

      {status.running && (
        <div className="ap-header-right">
          {confirmStop ? (
            <div className="ap-confirm-row">
              <span style={{ color: 'var(--yellow)', fontSize: 13 }}>
                {isPaper ? 'End paper session?' : 'Flatten all positions?'}
              </span>
              <button className="ap-btn ap-btn--danger" disabled={loading} onClick={() => { setConfirmStop(false); onStop(true) }}>
                {loading ? '…' : isPaper ? 'End Session' : 'Stop + Flatten'}
              </button>
              {!isPaper && (
                <button className="ap-btn ap-btn--muted" disabled={loading} onClick={() => { setConfirmStop(false); onStop(false) }}>
                  Stop Only
                </button>
              )}
              <button className="ap-btn ap-btn--ghost" onClick={() => setConfirmStop(false)}>Cancel</button>
            </div>
          ) : (
            <button className="ap-btn ap-btn--danger" onClick={() => setConfirmStop(true)}>
              ■ Stop Session
            </button>
          )}
        </div>
      )}
    </div>
  )
}

// ── Paper History ──────────────────────────────────────────────────────────

function fmtR(r, sign = true) {
  if (r == null) return '—'
  return `${sign && r > 0 ? '+' : ''}${Number(r).toFixed(2)}R`
}

const VERDICT_STYLE = {
  collecting: { color: '#6ec6ff', label: 'Collecting data' },
  meets_bar:  { color: '#30d158', label: 'Meets the go-live bar' },
  below_bar:  { color: 'var(--red)', label: 'Below the go-live bar' },
}

function PaperReport() {
  const [report, setReport] = useState(null)
  const [show, setShow] = useState(false)
  const [loading, setLoading] = useState(false)
  const [error, setError] = useState(null)

  async function load() {
    setLoading(true)
    setError(null)
    try {
      const r = await fetch('/auto/paper-report?weeks=12')
      if (!r.ok) throw new Error(`HTTP ${r.status}`)
      setReport(await r.json())
    } catch (e) {
      setError(e.message)
    } finally {
      setLoading(false)
    }
  }

  function toggle() {
    if (!show && report === null) load()
    setShow(v => !v)
  }

  const o = report?.overall || {}
  const v = VERDICT_STYLE[report?.verdict] || VERDICT_STYLE.collecting
  const tile = (label, value, color) => (
    <div style={{ minWidth: 110, padding: '8px 10px', border: '1px solid var(--border)', borderRadius: 6 }}>
      <div style={{ fontSize: 11, color: 'var(--muted)' }}>{label}</div>
      <div style={{ fontSize: 16, fontWeight: 700, color: color || 'var(--text)' }}>{value}</div>
    </div>
  )

  return (
    <div className="ap-section">
      <div className="ap-section-title" onClick={toggle}
        style={{ cursor: 'pointer', userSelect: 'none', display: 'flex', alignItems: 'center', gap: 8 }}>
        <span>Daily Picks Paper Results</span>
        {report && <span className="ap-badge">{o.trades || 0} trades</span>}
        <span style={{ marginLeft: 'auto', color: 'var(--muted)', fontSize: 12 }}>{show ? '▲ hide' : '▼ show'}</span>
        {show && (
          <button className="ap-btn ap-btn--ghost" style={{ fontSize: 11, padding: '2px 8px' }}
            onClick={e => { e.stopPropagation(); load() }}>↻ refresh</button>
        )}
      </div>

      {show && (
        <div>
          {loading && <div className="ap-empty">Loading…</div>}
          {error && <div className="ap-empty" style={{ color: 'var(--red)' }}>{error}</div>}
          {report && !loading && (
            <>
              <div style={{ padding: '8px 12px', borderRadius: 6, border: `1px solid ${v.color}`, marginBottom: 10 }}>
                <div style={{ fontWeight: 700, color: v.color }}>{v.label}</div>
                <div style={{ fontSize: 12, color: 'var(--muted)', marginTop: 2 }}>{report.verdict_detail}</div>
                <div style={{ fontSize: 11, color: 'var(--muted)', marginTop: 4 }}>
                  Bar: {report.bar.min_trades}+ trades over {report.bar.min_trading_days}+ trading days, average
                  ≥ +{report.bar.target_avg_r}R per trade after a {report.bar.cost_haircut_r}R cost haircut.
                  1R = the dollars a trade risked (stop distance × shares).
                </div>
              </div>

              <div style={{ display: 'flex', flexWrap: 'wrap', gap: 8, marginBottom: 10 }}>
                {tile('Trades', `${o.trades || 0} / ${report.bar.min_trades}`)}
                {tile('Trading days', `${report.trading_days} / ${report.bar.min_trading_days}`)}
                {tile('Win rate', o.trades ? `${Math.round(o.win_rate * 100)}%` : '—')}
                {tile('Avg per trade', o.trades ? `${fmtR(o.avg_r)}${o.avg_r_stderr != null ? ` ±${o.avg_r_stderr.toFixed(2)}` : ''}` : '—',
                  o.avg_r > 0 ? 'var(--green)' : o.avg_r < 0 ? 'var(--red)' : null)}
                {tile('After costs', o.trades ? fmtR(o.avg_r_after_costs) : '—',
                  o.avg_r_after_costs > 0 ? 'var(--green)' : o.avg_r_after_costs < 0 ? 'var(--red)' : null)}
                {tile('Total P&L', o.trades ? fmtMoney(o.total_pnl) : '—', plColor(o.total_pnl))}
                {tile('Max drawdown', o.trades ? fmtR(o.max_drawdown_r) : '—')}
              </div>

              {report.non_alpaca_days.length > 0 && (
                <div style={{ fontSize: 12, color: '#ffb340', marginBottom: 8 }}>
                  Fallback stock list used on {report.non_alpaca_days.join(', ')}: those days don't fully test the strategy.
                </div>
              )}

              {report.weekly.length > 0 && (
                <div className="ap-table-wrap" style={{ marginBottom: 10 }}>
                  <table className="ap-table">
                    <thead><tr><th>Week of</th><th>Trades</th><th>Win rate</th><th>Avg</th><th>Total</th><th>P&L</th><th>Drawdown</th></tr></thead>
                    <tbody>
                      {report.weekly.map(w => (
                        <tr key={w.week_of}>
                          <td>{w.week_of}</td><td>{w.trades}</td><td>{Math.round(w.win_rate * 100)}%</td>
                          <td style={{ color: plColor(w.avg_r) }}>{fmtR(w.avg_r)}</td>
                          <td style={{ color: plColor(w.total_r) }}>{fmtR(w.total_r)}</td>
                          <td style={{ color: plColor(w.total_pnl) }}>{fmtMoney(w.total_pnl)}</td>
                          <td>{fmtR(w.max_drawdown_r)}</td>
                        </tr>
                      ))}
                    </tbody>
                  </table>
                </div>
              )}

              <div style={{ display: 'flex', flexWrap: 'wrap', gap: 24, fontSize: 12 }}>
                {Object.keys(report.by_exit_reason).length > 0 && (
                  <div>
                    <div style={{ fontWeight: 700, marginBottom: 4 }}>By exit</div>
                    {Object.entries(report.by_exit_reason).map(([k, g]) => (
                      <div key={k}>{k}: {g.trades} trades, {fmtR(g.avg_r)} avg</div>
                    ))}
                  </div>
                )}
                {Object.keys(report.by_setup).length > 0 && (
                  <div>
                    <div style={{ fontWeight: 700, marginBottom: 4 }}>By setup</div>
                    {Object.entries(report.by_setup).map(([k, g]) => (
                      <div key={k}>{k.replace(/_/g, ' ')}: {g.trades} trades, {fmtR(g.avg_r)} avg</div>
                    ))}
                  </div>
                )}
                <div>
                  <div style={{ fontWeight: 700, marginBottom: 4 }}>Setups skipped, by reason</div>
                  {Object.keys(report.skips).length === 0
                    ? <div style={{ color: 'var(--muted)' }}>None yet</div>
                    : Object.entries(report.skips).map(([k, n]) => <div key={k}>{k}: {n}</div>)}
                </div>
              </div>
              {report.entries_without_exit > 0 && (
                <div style={{ fontSize: 11, color: 'var(--muted)', marginTop: 8 }}>
                  {report.entries_without_exit} entr{report.entries_without_exit === 1 ? 'y' : 'ies'} not closed yet (still open, or never filled).
                </div>
              )}
            </>
          )}
        </div>
      )}
    </div>
  )
}

function PaperHistory() {
  const [sessions, setSessions] = useState(null)
  const [expanded, setExpanded] = useState(null)
  const [trades, setTrades] = useState({})
  const [show, setShow] = useState(false)
  const [loading, setLoading] = useState(false)

  async function loadSessions() {
    setLoading(true)
    try {
      const r = await fetch('/paper/sessions')
      if (r.ok) {
        const d = await r.json()
        setSessions(d.sessions || [])
      }
    } catch { /* ignore */ }
    setLoading(false)
  }

  async function loadTrades(key) {
    if (trades[key]) { setExpanded(k => k === key ? null : key); return }
    try {
      const r = await fetch(`/paper/sessions/${encodeURIComponent(key)}/trades`)
      if (r.ok) {
        const d = await r.json()
        setTrades(t => ({ ...t, [key]: d.trades || [] }))
      }
    } catch { /* ignore */ }
    setExpanded(k => k === key ? null : key)
  }

  function handleToggle() {
    if (!show && sessions === null) loadSessions()
    setShow(s => !s)
  }

  return (
    <div className="ap-section">
      <div
        className="ap-section-title"
        style={{ cursor: 'pointer', userSelect: 'none', display: 'flex', alignItems: 'center', gap: 8 }}
        onClick={handleToggle}
      >
        <span>Paper Trading History</span>
        {sessions && <span className="ap-badge">{sessions.length}</span>}
        <span style={{ marginLeft: 'auto', color: 'var(--muted)', fontSize: 12 }}>
          {show ? '▲ hide' : '▼ show'}
        </span>
        {show && (
          <button
            className="ap-btn ap-btn--ghost"
            style={{ fontSize: 11, padding: '2px 8px' }}
            onClick={e => { e.stopPropagation(); loadSessions() }}
          >
            ↻ refresh
          </button>
        )}
      </div>

      {show && (
        <div>
          {loading && <div className="ap-empty">Loading…</div>}
          {!loading && sessions && sessions.length === 0 && (
            <div className="ap-empty">No paper sessions recorded yet. Start a paper session to begin tracking history.</div>
          )}
          {!loading && sessions && sessions.length > 0 && (
            <div className="ap-table-wrap">
              <table className="ap-table">
                <thead>
                  <tr>
                    <th>Session</th>
                    <th>Started</th>
                    <th>Ended</th>
                    <th>Trades</th>
                    <th>Wins</th>
                    <th>Losses</th>
                    <th>Win Rate</th>
                    <th>P&amp;L</th>
                    <th></th>
                  </tr>
                </thead>
                <tbody>
                  {sessions.map(s => {
                    const rate = s.wins + s.losses > 0 ? Math.round(s.wins / (s.wins + s.losses) * 100) : null
                    const pnl = Number(s.total_pnl)
                    const isOpen = expanded === s.session_key
                    const sessionTrades = trades[s.session_key] || []
                    return [
                      <tr key={s.session_key} className={isOpen ? 'ap-row--active' : ''}>
                        <td className="ap-mono" style={{ fontSize: 11, color: 'var(--muted)' }}>
                          {s.session_key.replace('T', ' ').slice(0, 16)}
                        </td>
                        <td className="ap-time">{fmtTime(s.started_at)}</td>
                        <td className="ap-time">{s.ended_at ? fmtTime(s.ended_at) : <span style={{ color: 'var(--yellow)' }}>active</span>}</td>
                        <td>{s.total_trades}</td>
                        <td style={{ color: 'var(--green)' }}>{s.wins}</td>
                        <td style={{ color: 'var(--red)' }}>{s.losses}</td>
                        <td style={{ color: rate >= 60 ? 'var(--green)' : rate >= 40 ? 'var(--yellow)' : rate != null ? 'var(--red)' : 'var(--muted)' }}>
                          {rate != null ? `${rate}%` : '—'}
                        </td>
                        <td className="ap-mono" style={{ color: plColor(pnl) }}>{fmtMoney(pnl)}</td>
                        <td>
                          <button
                            className="ap-btn ap-btn--ghost"
                            style={{ fontSize: 11, padding: '2px 8px' }}
                            onClick={() => loadTrades(s.session_key)}
                          >
                            {isOpen ? '▲ hide' : '▼ trades'}
                          </button>
                        </td>
                      </tr>,
                      isOpen && (
                        <tr key={`${s.session_key}-trades`}>
                          <td colSpan={9} style={{ padding: 0, background: 'var(--bg-alt, #1a1a2e)' }}>
                            {sessionTrades.length === 0 ? (
                              <div className="ap-empty" style={{ padding: '8px 16px' }}>No trades recorded for this session.</div>
                            ) : (
                              <table className="ap-table" style={{ margin: 0 }}>
                                <thead>
                                  <tr style={{ background: 'var(--bg-alt, #1a1a2e)' }}>
                                    <th>Symbol</th><th>Side</th><th>Qty</th>
                                    <th>Entry</th><th>Exit</th><th>Type</th>
                                    <th>P&amp;L</th><th>Entry Time</th><th>Exit Time</th>
                                  </tr>
                                </thead>
                                <tbody>
                                  {sessionTrades.map(t => (
                                    <tr key={t.id}>
                                      <td className="ap-sym">{t.symbol}</td>
                                      <td>
                                        <span className={`ap-side-pill ${t.side === 'buy' ? 'ap-side-pill--long' : 'ap-side-pill--short'}`}>
                                          {t.side === 'buy' ? 'LONG' : 'SHORT'}
                                        </span>
                                      </td>
                                      <td>{t.quantity}</td>
                                      <td className="ap-mono">{t.entry_price ? `$${fmt(t.entry_price)}` : '—'}</td>
                                      <td className="ap-mono">{t.exit_price ? `$${fmt(t.exit_price)}` : '—'}</td>
                                      <td style={{ fontSize: 11, color: t.exit_type === 'profit' ? 'var(--green)' : t.exit_type === 'stop' ? 'var(--red)' : 'var(--muted)' }}>
                                        {t.exit_type || (t.status === 'open' ? 'open' : '—')}
                                      </td>
                                      <td className="ap-mono" style={{ color: plColor(t.realized_pnl) }}>
                                        {t.realized_pnl != null ? fmtMoney(t.realized_pnl) : '—'}
                                      </td>
                                      <td className="ap-time">{fmtTime(t.entry_time)}</td>
                                      <td className="ap-time">{t.exit_time ? fmtTime(t.exit_time) : '—'}</td>
                                    </tr>
                                  ))}
                                </tbody>
                              </table>
                            )}
                          </td>
                        </tr>
                      ),
                    ]
                  })}
                </tbody>
              </table>
            </div>
          )}
        </div>
      )}
    </div>
  )
}

// ── Main component ─────────────────────────────────────────────────────────

export default function AutoPilot() {
  const {
    status, positions, risk, journal,
    loading, error, serverReady,
    startSession, stopSession, toggleKillSwitch, resolveAttention, refresh,
  } = useAutoTrader()

  if (serverReady === false) {
    return (
      <div className="ap-offline">
        <div className="ap-offline-icon">⚠</div>
        <div className="ap-offline-title">Server restart required</div>
        <div className="ap-offline-body">
          The AutoPilot endpoints are not available yet. Restart the API server to activate them:
        </div>
        <pre className="ap-offline-code">{`pkill -f "uvicorn api.main:app"\ncd /Users/laxmirajreddy/work/stock-finder\npython3 -m uvicorn api.main:app --host 127.0.0.1 --port 8000`}</pre>
      </div>
    )
  }

  return (
    <div className="ap-root">
      <div className="ap-topbar">
        <div className="ap-topbar-title">AutoPilot</div>
        <button className="ap-btn ap-btn--ghost ap-refresh-btn" onClick={refresh} title="Refresh all data">↻</button>
      </div>

      {error && (
        <div className="ap-error-banner">{error}</div>
      )}

      <SessionHeader status={status} onStop={stopSession} loading={loading} />

      <AttentionPanel positions={positions.attention} onResolve={resolveAttention} />

      {!status.running && (
        <StartForm onStart={startSession} loading={loading} />
      )}

      {status.running && (
        <MarketRegimePanel regime={status.market_regime} />
      )}

      {status.running && status.paper_mode && status.paper_stats && (
        <PaperStats stats={status.paper_stats} />
      )}

      {status.running && Object.keys(status.loss_cooldowns || {}).length > 0 && (
        <CooldownPanel
          cooldowns={status.loss_cooldowns}
          cooldownMinutes={status.loss_cooldown_minutes}
        />
      )}

      {status.running && (
        <RiskGauges risk={risk} onKillToggle={toggleKillSwitch} />
      )}

      {(status.running || positions.active.length > 0 || positions.pending.length > 0) && (
        <div className="ap-positions-grid">
          <PositionsTable
            positions={positions.active}
            label="Active Positions"
            emptyMsg="No active positions — trailing stops active."
            trailingStops={status.active_trailing_stops || {}}
          />
          <PositionsTable
            positions={positions.pending}
            label="Pending Fills"
            emptyMsg="No pending entry orders."
          />
        </div>
      )}

      {positions.closed.length > 0 && (
        <ClosedTable positions={positions.closed} />
      )}

      <JournalFeed events={journal} />

      <PaperReport />

      <PaperHistory />
    </div>
  )
}

function ClosedTable({ positions }) {
  const [show, setShow] = useState(false)
  const recent = positions.slice(0, 20)
  return (
    <div className="ap-section">
      <div
        className="ap-section-title"
        style={{ cursor: 'pointer', userSelect: 'none' }}
        onClick={() => setShow(s => !s)}
      >
        Today&apos;s Closed Trades <span className="ap-badge">{positions.length}</span>
        <span style={{ marginLeft: 8, color: 'var(--muted)', fontSize: 12 }}>{show ? '▲ hide' : '▼ show'}</span>
      </div>
      {show && (
        <div className="ap-table-wrap">
          <table className="ap-table">
            <thead>
              <tr>
                <th>Symbol</th><th>Side</th><th>Qty</th>
                <th>Entry</th><th>Trail Stop</th>
                <th>Reason</th><th>Time</th>
              </tr>
            </thead>
            <tbody>
              {recent.map(p => (
                <tr key={p.id} className="ap-row--closed">
                  <td className="ap-sym">{p.symbol}</td>
                  <td>
                    <span className={`ap-side-pill ${p.side === 'buy' ? 'ap-side-pill--long' : 'ap-side-pill--short'}`}>
                      {p.side === 'buy' ? 'LONG' : 'SHORT'}
                    </span>
                  </td>
                  <td>{p.quantity}</td>
                  <td className="ap-mono">{p.fill_price ? `$${fmt(p.fill_price)}` : '—'}</td>
                  <td className="ap-mono" style={{ color: 'var(--red)' }}>{p.stop_price ? `$${fmt(p.stop_price)}` : '—'}</td>
                  <td style={{ color: 'var(--muted)', fontSize: 12 }}>{p.close_reason || '—'}</td>
                  <td className="ap-time">{fmtTime(p.updated_at)}</td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      )}
    </div>
  )
}
