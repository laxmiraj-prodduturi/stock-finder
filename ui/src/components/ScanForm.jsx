import { useState } from 'react'

const DEFAULT_GATES = {
  min_rvol: 1.5,
  min_atr: 0.5,
  min_volume: 500000,
  min_price: 5.0,
}

const SELL_GATES = {
  min_rvol: 0.5,   // relaxed — checklist is the real quality filter
  min_atr: 0.75,
  min_volume: 1000000,
  min_price: 10.0,
}

const TREND_GATES = {
  min_rvol: 0.3,    // swing trade — RVOL not meaningful for daily analysis
  min_atr: 0.50,
  min_volume: 500000,
  min_price: 10.0,
}

const SCALP_GATES = {
  min_rvol: 2.0,
  min_atr: 0.25,
  min_volume: 1000000,
  min_price: 3.0,
}

const DIRECTIONS = [
  { value: 'buy',        label: 'Buy Setup',   hint: 'Intraday/pre-market momentum scan — RVOL, VWAP, gap plays' },
  { value: 'scalp',      label: 'Scalp',       hint: 'Intraday scalp suggestions — volume surge, VWAP location, stop/target' },
  { value: 'trend_buy',  label: 'Trend Buy',   hint: 'Daily chart analysis — established or emerging uptrends (swing trade)' },
  { value: 'sell_short', label: 'Short Sell',  hint: 'Find candidates showing breakdown / weakness' },
  { value: 'exit_long',  label: 'Exit Long',   hint: 'Identify existing longs that may need to be cut' },
]

function ModeToggle({ agentMode, onChange }) {
  return (
    <div className="mode-toggle">
      <span className="mode-toggle-label">Analysis mode</span>
      <div className="mode-toggle-options">
        <button
          type="button"
          className={`mode-opt ${!agentMode ? 'mode-opt--active' : ''}`}
          onClick={() => onChange(false)}
        >
          Rules
        </button>
        <button
          type="button"
          className={`mode-opt mode-opt--ai ${agentMode ? 'mode-opt--active mode-opt--ai-active' : ''}`}
          onClick={() => onChange(true)}
          title="Uses Claude Haiku to autonomously fetch data, compute signals, and reason about each ticker"
        >
          ✦ AI Agent
        </button>
      </div>
      <span className="mode-toggle-hint">
        {agentMode
          ? 'Claude Haiku calls tools and reasons about each ticker'
          : 'Fast deterministic scoring — free, no API key needed'}
      </span>
    </div>
  )
}

function SymbolPicker({ tickerInput, onTickerInputChange, portfolioStocks = [] }) {
  const [search, setSearch] = useState('')

  const current = new Set(
    tickerInput.split(/[\s,]+/).map(t => t.trim().toUpperCase()).filter(Boolean)
  )

  const visible = portfolioStocks.filter(s =>
    s.symbol.toLowerCase().includes(search.toLowerCase()) ||
    s.name.toLowerCase().includes(search.toLowerCase())
  )

  const allVisible = visible.length > 0 && visible.every(s => current.has(s.symbol))

  function toggle(symbol) {
    const next = new Set(current)
    next.has(symbol) ? next.delete(symbol) : next.add(symbol)
    onTickerInputChange([...next].join(' '))
  }

  function toggleAll() {
    const next = new Set(current)
    if (allVisible) {
      visible.forEach(s => next.delete(s.symbol))
    } else {
      visible.forEach(s => next.add(s.symbol))
    }
    onTickerInputChange([...next].join(' '))
  }

  function clearAll() {
    onTickerInputChange('')
  }

  return (
    <div className="symbol-picker">
      <div className="picker-toolbar">
        <input
          className="picker-search"
          type="text"
          placeholder="Search portfolio…"
          value={search}
          onChange={e => setSearch(e.target.value)}
          autoComplete="off"
          spellCheck={false}
        />
        <label className="picker-select-all">
          <input
            type="checkbox"
            checked={allVisible}
            onChange={toggleAll}
          />
          {allVisible ? 'Deselect all' : 'Select all'}
        </label>
        {current.size > 0 && (
          <button type="button" className="picker-clear" onClick={clearAll}>
            Clear ({current.size})
          </button>
        )}
      </div>
      <div className="picker-grid">
        {visible.length === 0 ? (
          <div className="wl-empty">No Tradier portfolio symbols available.</div>
        ) : visible.map(s => {
          const checked = current.has(s.symbol)
          return (
            <label
              key={s.symbol}
              className={`picker-item ${checked ? 'picker-item--checked' : ''}`}
            >
              <input
                type="checkbox"
                checked={checked}
                onChange={() => toggle(s.symbol)}
              />
              <span className="picker-symbol">{s.symbol}</span>
              <span className="picker-name">{s.name}</span>
            </label>
          )
        })}
      </div>
    </div>
  )
}

export default function ScanForm({
  tickerInput,
  onTickerInputChange,
  onScan,
  onMonitor,
  loading,
  monitoring,
  onStopMonitor,
  agentMode,
  portfolioStocks = [],
}) {
  const [direction, setDirection]   = useState('buy')
  const [mode, setMode]             = useState('intraday')
  const [includeNews, setIncludeNews] = useState(true)
  const [maxTopPicks, setMaxTopPicks] = useState(3)
  const [showAdvanced, setShowAdvanced] = useState(false)
  const [showPicker, setShowPicker]   = useState(false)
  const [gates, setGates]           = useState(DEFAULT_GATES)

  const isSell = direction === 'sell_short' || direction === 'exit_long'
  const isTrend = direction === 'trend_buy'
  const isScalp = direction === 'scalp'

  function handleDirectionChange(dir) {
    setDirection(dir)
    if (dir === 'buy') setGates(DEFAULT_GATES)
    else if (dir === 'scalp') {
      setMode('intraday')
      setGates(SCALP_GATES)
    }
    else if (dir === 'trend_buy') setGates(TREND_GATES)
    else setGates(SELL_GATES)
  }

  function buildPayload() {
    const tickers = tickerInput
      .split(/[\s,]+/)
      .map(t => t.trim().toUpperCase())
      .filter(Boolean)
    if (!tickers.length) return null
    const scanMode = isSell ? direction : isTrend ? 'trend_buy' : isScalp ? 'intraday' : mode
    return { tickers, mode: scanMode, include_news: includeNews, max_top_picks: maxTopPicks, gates }
  }

  function handleSubmit(e) {
    e.preventDefault()
    const payload = buildPayload()
    if (!payload) return
    onScan(payload)
  }

  function handleMonitorClick() {
    const payload = buildPayload()
    if (!payload) return
    monitoring ? onStopMonitor?.() : onMonitor?.(payload)
  }

  function updateGate(key, value) {
    setGates(g => ({ ...g, [key]: parseFloat(value) || 0 }))
  }

  const selectedCount = tickerInput
    .split(/[\s,]+/).map(t => t.trim()).filter(Boolean).length

  return (
    <form className="scan-form" onSubmit={handleSubmit}>

      <div className="direction-toggle">
        {DIRECTIONS.map(d => (
          <button
            key={d.value}
            type="button"
            className={`dir-opt ${direction === d.value ? (isSell ? 'dir-opt--sell-active' : isScalp ? 'dir-opt--scalp-active' : d.value === 'trend_buy' ? 'dir-opt--trend-active' : 'dir-opt--buy-active') : ''}`}
            onClick={() => handleDirectionChange(d.value)}
            title={d.hint}
          >
            {d.label}
          </button>
        ))}
        <span className="direction-hint">
          {DIRECTIONS.find(d => d.value === direction)?.hint}
        </span>
      </div>

      <div className={`form-body ${agentMode && !isSell && !isTrend && !isScalp ? 'form-body--agent' : ''} ${isSell ? 'form-body--sell' : ''} ${isTrend ? 'form-body--trend' : ''} ${isScalp ? 'form-body--scalp' : ''}`}>
        <div className="form-row">
          <div className="form-group ticker-group">
            <label htmlFor="tickers">
              Tickers
              {selectedCount > 0 && (
                <span className="ticker-count">{selectedCount} selected</span>
              )}
            </label>
            <input
              id="tickers"
              type="text"
              value={tickerInput}
              onChange={e => onTickerInputChange(e.target.value)}
              placeholder="AAPL TSLA NVDA MSFT"
              className="ticker-input"
              autoComplete="off"
              spellCheck={false}
            />
          </div>

          {!isSell && !isTrend && !isScalp && (
            <div className="form-group">
              <label htmlFor="mode">Mode</label>
              <select id="mode" value={mode} onChange={e => setMode(e.target.value)}>
                <option value="pre_market">Pre-market</option>
                <option value="intraday">Intraday</option>
              </select>
            </div>
          )}
          {isTrend && (
            <div className="form-group">
              <label>Timeframe</label>
              <span className="trend-timeframe-label">Daily chart</span>
            </div>
          )}
          {isScalp && (
            <div className="form-group">
              <label>Timeframe</label>
              <span className="trend-timeframe-label">Intraday scalp</span>
            </div>
          )}

          <div className="form-group">
            <label htmlFor="top">Top picks</label>
            <select
              id="top"
              value={maxTopPicks}
              onChange={e => setMaxTopPicks(Number(e.target.value))}
            >
              {[1, 2, 3, 5].map(n => (
                <option key={n} value={n}>{n}</option>
              ))}
            </select>
          </div>

          <div className="form-group checkbox-group">
            <label>
              <input
                type="checkbox"
                checked={includeNews}
                onChange={e => setIncludeNews(e.target.checked)}
              />
              Include news
            </label>
          </div>

          <button type="submit" disabled={loading} className={`scan-btn ${agentMode && !isSell && !isTrend && !isScalp ? 'scan-btn--agent' : ''} ${isSell ? 'scan-btn--sell' : ''} ${isTrend ? 'scan-btn--trend' : ''} ${isScalp ? 'scan-btn--scalp' : ''}`}>
            {loading ? (
              <span className="spinner-row">
                <span className="spinner" /> Scanning…
              </span>
            ) : 'Scan'}
          </button>
          <button
            type="button"
            className={`monitor-btn ${monitoring ? 'monitor-btn--active' : ''}`}
            onClick={handleMonitorClick}
            title="Scan selected tickers now, then rescan every 2 minutes using SSE"
          >
            {monitoring ? 'Stop SSE' : 'Monitor 2m'}
          </button>
        </div>

        <div className="form-secondary-toggles">
          <button
            type="button"
            className="advanced-toggle"
            onClick={() => setShowPicker(v => !v)}
          >
            {showPicker ? '▲' : '▼'} Pick from portfolio
          </button>
          <button
            type="button"
            className="advanced-toggle"
            onClick={() => setShowAdvanced(v => !v)}
          >
            {showAdvanced ? '▲' : '▼'} Gate filters
          </button>
        </div>

        {showPicker && (
          <SymbolPicker
            tickerInput={tickerInput}
            onTickerInputChange={onTickerInputChange}
            portfolioStocks={portfolioStocks}
          />
        )}

        {showAdvanced && (
          <div className="gates-row">
            {[
              { key: 'min_rvol',   label: 'Min RVOL',     step: 0.1    },
              { key: 'min_atr',    label: 'Min ATR ($)',   step: 0.1    },
              { key: 'min_volume', label: 'Min Volume',    step: 100000 },
              { key: 'min_price',  label: 'Min Price ($)', step: 1      },
            ].map(({ key, label, step }) => (
              <div key={key} className="form-group">
                <label htmlFor={key}>{label}</label>
                <input
                  id={key}
                  type="number"
                  value={gates[key]}
                  step={step}
                  min={0}
                  onChange={e => updateGate(key, e.target.value)}
                />
              </div>
            ))}
          </div>
        )}
      </div>
    </form>
  )
}
