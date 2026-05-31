function SignalPill({ value }) {
  if (!value) return <span className="pill pill-none">—</span>
  const cls =
    value === 'above' ? 'pill-above' :
    value === 'below' ? 'pill-below' :
    'pill-near'
  return <span className={`pill ${cls}`}>{value}</span>
}

function BiasBadge({ bias }) {
  const cls =
    bias === 'LONG' ? 'bias-long' :
    bias === 'SHORT' ? 'bias-short' :
    'bias-neutral'
  return <span className={`bias-badge ${cls}`}>{bias}</span>
}

function ScoreDisplay({ score }) {
  const color =
    score >= 70 ? 'var(--green)' :
    score >= 45 ? 'var(--yellow)' :
    'var(--red)'
  return (
    <div className="score-display">
      <span className="score-value" style={{ color }}>{score}</span>
      <span className="score-denom">/100</span>
    </div>
  )
}

function fmt(val, digits = 2, prefix = '', suffix = '') {
  return val != null ? `${prefix}${Number(val).toFixed(digits)}${suffix}` : '—'
}

function ConvictionBadge({ conviction }) {
  if (!conviction) return null
  const cls =
    conviction === 'high' ? 'conviction-high' :
    conviction === 'moderate' ? 'conviction-moderate' :
    'conviction-skip'
  const label =
    conviction === 'high' ? 'HIGH' :
    conviction === 'moderate' ? 'MOD' : 'SKIP'
  return <span className={`conviction-badge ${cls}`}>{label}</span>
}

function SellChecklist({ s }) {
  const hasCatalyst = s.earnings_flag || (s.news_count && s.news_count > 0) || s.analyst_action
  const items = [
    { label: 'Below 9 & 20 EMA (daily)', pass: s.price_vs_9ema_d === 'below' && s.price_vs_20ema_d === 'below' },
    { label: 'MACD bearish cross',        pass: s.macd_bearish },
    { label: 'RSI < 50',                  pass: s.rsi_bearish },
    { label: 'Distribution volume',       pass: s.volume_distribution },
    { label: 'OBV declining',             pass: s.obv_trend === 'declining' },
    { label: 'Below 50 SMA (support)',    pass: s.price_vs_50sma === 'below' },
    { label: 'Lower highs forming',       pass: s.lower_highs },
    { label: 'Bearish catalyst',          pass: !!hasCatalyst },
    { label: 'ADX trend confirmed',       pass: s.adx_bearish },
    { label: 'Bearish candle pattern',    pass: !!s.bearish_pattern, detail: s.bearish_pattern?.replace(/_/g, ' ') },
  ]
  const passed = items.filter(i => i.pass).length
  return (
    <div className="sell-checklist">
      <div className="checklist-header">
        Sell checklist &nbsp;
        <span className="checklist-score">{passed}/10</span>
        {s.death_cross && <span className="death-cross-badge">☠ Death Cross</span>}
      </div>
      <div className="checklist-items">
        {items.map(item => (
          <div key={item.label} className={`checklist-item ${item.pass ? 'check-pass' : 'check-fail'}`}>
            <span className="check-icon">{item.pass ? '✓' : '✗'}</span>
            <span className="check-label">{item.label}{item.pass && item.detail ? ` (${item.detail})` : ''}</span>
          </div>
        ))}
      </div>
      {s.price_vs_200sma && (
        <div className="checklist-extra">vs 200 SMA: <strong>{s.price_vs_200sma}</strong></div>
      )}
    </div>
  )
}

function TrendChecklist({ s }) {
  const items = [
    { label: 'MA stack aligned',             pass: s.ma_stack === 'full_stack' || s.ma_stack === 'partial', detail: s.ma_stack?.replace(/_/g, ' ') },
    { label: 'Above 200 SMA',                pass: s.price_vs_200sma === 'above' || s.price_vs_200sma === 'near' },
    { label: 'ADX > 20 with +DI > -DI',      pass: (s.adx > 20) && (s.di_plus > s.di_minus) },
    { label: 'MACD bullish',                 pass: s.macd_positive === true },
    { label: 'RSI 40–70 (healthy)',          pass: s.rsi != null && s.rsi >= 40 && s.rsi <= 70, detail: s.rsi != null ? `RSI ${Math.round(s.rsi)}` : null },
    { label: 'OBV rising',                   pass: s.obv_trend === 'rising' },
    { label: 'RS momentum > 5%',             pass: (s.rs_momentum ?? 0) > 5, detail: s.rs_momentum != null ? `${s.rs_momentum > 0 ? '+' : ''}${s.rs_momentum.toFixed(0)}%` : null },
    { label: 'Flat base + vol contraction',  pass: (s.base_weeks ?? 0) >= 3 && s.volume_contraction === true, detail: s.base_weeks ? `${s.base_weeks}w base` : null },
    { label: '50 SMA slope rising',          pass: s.fifty_sma_slope === 'rising' },
    { label: 'Breakout on volume',           pass: s.breakout_detected === true, detail: s.breakout_vol_ratio != null ? `${s.breakout_vol_ratio.toFixed(1)}× vol` : null },
  ]

  const passed = items.filter(i => i.pass).length
  const phase = s.trend_phase || 'none'
  const phaseCls =
    phase === 'established' ? 'trend-phase--established' :
    phase === 'early'       ? 'trend-phase--early' :
    'trend-phase--none'
  const phaseLabel =
    phase === 'established' ? '↑ Established' :
    phase === 'early'       ? '⬆ Early' :
    '— No Trend'

  return (
    <div className="trend-checklist">
      <div className="checklist-header">
        <span>Trend checklist</span>
        <span className="checklist-score">{passed}/10</span>
        <span className={`trend-phase-badge ${phaseCls}`}>{phaseLabel}</span>
      </div>
      <div className="checklist-items">
        {items.map(item => (
          <div key={item.label} className={`checklist-item ${item.pass ? 'check-pass' : 'check-fail'}`}>
            <span className="check-icon">{item.pass ? '✓' : '✗'}</span>
            <span className="check-label">
              {item.label}{item.pass && item.detail ? ` (${item.detail})` : ''}
            </span>
          </div>
        ))}
      </div>
      {s.adx != null && (
        <div className="checklist-extra">
          ADX {s.adx.toFixed(0)} · +DI {(s.di_plus ?? 0).toFixed(0)} · −DI {(s.di_minus ?? 0).toFixed(0)}
          {s.rs_momentum != null && (
            <span> · RS {s.rs_momentum > 0 ? '+' : ''}{s.rs_momentum.toFixed(0)}%</span>
          )}
          {s.fifty_sma_slope && (
            <span> · 50 SMA {s.fifty_sma_slope}</span>
          )}
        </div>
      )}
    </div>
  )
}

export default function TickerCard({ outcome, watchlist }) {
  const s = outcome.signals
  const inWatchlist = watchlist?.has(outcome.ticker)
  const isSell = s.sell_scenario != null
  const isTrend = s.trend_phase != null

  const gapColor =
    s.gap_pct > 0 ? 'var(--green)' :
    s.gap_pct < 0 ? 'var(--red)' :
    'inherit'

  function toggleWatchlist() {
    if (inWatchlist) {
      watchlist.remove(outcome.ticker)
    } else {
      watchlist.add(outcome.ticker)
    }
  }

  return (
    <div className={`ticker-card ${isSell ? 'ticker-card--sell' : ''}`}>
      <div className="card-header">
        <span className="ticker-symbol">{outcome.ticker}</span>
        <div className="card-header-right">
          {watchlist && (
            <button
              className={`wl-star ${inWatchlist ? 'wl-star--active' : ''}`}
              onClick={toggleWatchlist}
              title={inWatchlist ? 'Remove from watchlist' : 'Add to watchlist'}
            >
              {inWatchlist ? '★' : '☆'}
            </button>
          )}
          {isSell
            ? <ConvictionBadge conviction={s.sell_conviction} />
            : <ScoreDisplay score={outcome.score} />
          }
          <BiasBadge bias={outcome.bias} />
        </div>
      </div>

      <div className="signals-grid">
        <div className="signal-cell">
          <span className="signal-label">Price</span>
          <span className="signal-value">{fmt(s.last_price, 2, '$')}</span>
        </div>
        <div className="signal-cell">
          <span className="signal-label">Gap</span>
          <span className="signal-value" style={{ color: gapColor }}>
            {s.gap_pct != null
              ? `${s.gap_pct > 0 ? '+' : ''}${s.gap_pct.toFixed(1)}%`
              : '—'}
          </span>
        </div>
        <div className="signal-cell">
          <span className="signal-label">RVOL</span>
          <span className="signal-value">{fmt(s.rvol, 1, '', '×')}</span>
        </div>
        <div className="signal-cell">
          <span className="signal-label">RSI</span>
          <span className="signal-value">{fmt(s.rsi, 0)}</span>
        </div>
        <div className="signal-cell">
          <span className="signal-label">ATR</span>
          <span className="signal-value">{fmt(s.atr, 2, '$')}</span>
        </div>
        {!isSell && !isTrend && (
          <>
            <div className="signal-cell">
              <span className="signal-label">vs VWAP</span>
              <SignalPill value={s.price_vs_vwap} />
            </div>
            <div className="signal-cell">
              <span className="signal-label">vs 9 EMA</span>
              <SignalPill value={s.price_vs_9ema} />
            </div>
            <div className="signal-cell">
              <span className="signal-label">vs 20 EMA</span>
              <SignalPill value={s.price_vs_20ema} />
            </div>
          </>
        )}
        {isTrend && (
          <>
            <div className="signal-cell">
              <span className="signal-label">vs 50 SMA</span>
              <SignalPill value={s.price_vs_50sma} />
            </div>
            <div className="signal-cell">
              <span className="signal-label">vs 200 SMA</span>
              <SignalPill value={s.price_vs_200sma} />
            </div>
            <div className="signal-cell">
              <span className="signal-label">MA Stack</span>
              <span className={`signal-value trend-stack-${s.ma_stack}`}>
                {s.ma_stack?.replace(/_/g, ' ') || '—'}
              </span>
            </div>
            <div className="signal-cell">
              <span className="signal-label">50 SMA slope</span>
              <span className={`signal-value trend-slope-${s.fifty_sma_slope}`}>
                {s.fifty_sma_slope || '—'}
              </span>
            </div>
          </>
        )}
        {isSell && (
          <>
            <div className="signal-cell">
              <span className="signal-label">9 EMA (D)</span>
              <SignalPill value={s.price_vs_9ema_d} />
            </div>
            <div className="signal-cell">
              <span className="signal-label">20 EMA (D)</span>
              <SignalPill value={s.price_vs_20ema_d} />
            </div>
            <div className="signal-cell">
              <span className="signal-label">50 SMA</span>
              <SignalPill value={s.price_vs_50sma} />
            </div>
            <div className="signal-cell">
              <span className="signal-label">200 SMA</span>
              <SignalPill value={s.price_vs_200sma} />
            </div>
          </>
        )}
      </div>

      {isTrend && <TrendChecklist s={s} />}
      {isSell && <SellChecklist s={s} />}

      {outcome.rationale && (
        <p className="rationale">{outcome.rationale}</p>
      )}

      <PositionBox position={outcome.position} />
    </div>
  )
}

function PositionBox({ position }) {
  if (!position) return null

  if (!position.take_position) {
    return (
      <div className="pos-box pos-box--skip">
        <div className="pos-verdict">
          <span className="pos-icon pos-icon--skip">✕</span>
          <span className="pos-verdict-label">No position</span>
        </div>
        <p className="pos-skip-reason">{position.skip_reason}</p>
      </div>
    )
  }

  const isLong = position.direction === 'LONG'
  const stopPct = Math.abs((position.stop_loss - position.entry) / position.entry * 100).toFixed(1)
  const tgtPct = Math.abs((position.target - position.entry) / position.entry * 100).toFixed(1)
  const stopMoveLabel = isLong ? 'below entry' : 'above entry'
  const targetMoveLabel = isLong ? 'above entry' : 'below entry'

  return (
    <div className={`pos-box pos-box--take ${isLong ? 'pos-box--long' : 'pos-box--short'}`}>
      <div className="pos-verdict">
        <span className={`pos-icon ${isLong ? 'pos-icon--long' : 'pos-icon--short'}`}>
          {isLong ? '▲' : '▼'}
        </span>
        <span className="pos-verdict-label">
          {isLong ? 'Long' : 'Short'} — Take position
        </span>
        <span className="pos-rr">{position.risk_reward_ratio}:1 R:R</span>
      </div>

      <div className="pos-levels">
        <div className="pos-level">
          <span className="pos-level-label">Entry</span>
          <span className="pos-level-value pos-level--entry">
            ${position.entry.toFixed(2)}
          </span>
        </div>

        <div className="pos-level">
          <span className="pos-level-label">Stop loss</span>
          <div className="pos-level-value pos-level--stop">
            <span>${position.stop_loss.toFixed(2)}</span>
            <span className="pos-level-delta">
              Risk ${position.risk_per_share.toFixed(2)} / {stopPct}% {stopMoveLabel}
            </span>
          </div>
        </div>

        <div className="pos-level">
          <span className="pos-level-label">Target</span>
          <div className="pos-level-value pos-level--target">
            <span>${position.target.toFixed(2)}</span>
            <span className="pos-level-delta">
              Reward ${position.reward_per_share.toFixed(2)} / {tgtPct}% {targetMoveLabel}
            </span>
          </div>
        </div>
      </div>
    </div>
  )
}
