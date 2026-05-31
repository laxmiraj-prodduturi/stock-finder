import { useState, useEffect, useCallback, useRef } from 'react'
import { useScreenerTickers } from '../hooks/useScreenerTickers'

const REFRESH_SECS = 30

const ALL_COLS = [
  { id: 'price',   label: 'Last',    sort: r => r.price },
  { id: 'change',  label: 'Chg $',   sort: r => r.change },
  { id: 'chg_pct', label: 'Chg %',   sort: r => r.change_pct },
  { id: 'volume',  label: 'Vol',     sort: r => r.volume },
  { id: 'rvol',    label: 'RVOL',   sort: r => r.rvol },
  { id: 'hl',      label: 'H / L',  sort: r => r.high },
  { id: 'bid_ask', label: 'Bid/Ask', sort: null },
  { id: 'w52',     label: '52W %',  sort: r => r.pct_from_52h },
  { id: 'rsi',     label: 'RSI',    sort: r => r.rsi },
  { id: 'atr',     label: 'ATR',    sort: r => r.atr },
  { id: '9ema',    label: '9 EMA',  sort: r => lvlNum(r.price_vs_9ema) },
  { id: '20ema',   label: '20 EMA', sort: r => lvlNum(r.price_vs_20ema) },
  { id: '50sma',   label: '50 SMA', sort: r => lvlNum(r.price_vs_50sma) },
  { id: '200sma',  label: '200 SMA',sort: r => lvlNum(r.price_vs_200sma) },
  { id: 'macd',    label: 'MACD',   sort: r => r.macd_signal === 'bullish' ? 1 : r.macd_signal === 'bearish' ? -1 : 0 },
  { id: 'trend',   label: 'Trend',  sort: r => r.trend === 'up' ? 2 : r.trend === 'mixed' ? 1 : 0 },
  { id: 'spark',   label: '30D',    sort: null },
]

const DEFAULT_HIDDEN = new Set(['bid_ask', '20ema', '50sma', '200sma'])

// ── Pure helpers ─────────────────────────────────────────────────────────────

function lvlNum(v) {
  return v === 'above' ? 2 : v === 'near' ? 1 : v === 'below' ? 0 : -1
}

function fmtVol(n) {
  if (n == null) return '—'
  if (n >= 1e9) return (n / 1e9).toFixed(1) + 'B'
  if (n >= 1e6) return (n / 1e6).toFixed(1) + 'M'
  if (n >= 1e3) return Math.round(n / 1e3) + 'K'
  return String(n)
}

function chgStyle(v) {
  if (v == null) return {}
  return { color: v > 0 ? 'var(--green)' : v < 0 ? 'var(--red)' : 'var(--muted)' }
}

function rsiStyle(v) {
  if (v == null) return {}
  if (v >= 70) return { color: 'var(--red)', fontWeight: 600 }
  if (v <= 30) return { color: 'var(--green)', fontWeight: 600 }
  return {}
}

// ── Small UI components ───────────────────────────────────────────────────────

function LevelPill({ value }) {
  if (!value) return <span className="lvl-pill lvl-none">—</span>
  const cls = value === 'above' ? 'lvl-above' : value === 'below' ? 'lvl-below' : 'lvl-near'
  return <span className={`lvl-pill ${cls}`}>{value}</span>
}

function MacdPill({ value }) {
  if (!value) return <span className="lvl-pill lvl-none">—</span>
  return (
    <span className={`lvl-pill ${value === 'bullish' ? 'lvl-above' : 'lvl-below'}`}>
      {value === 'bullish' ? '↑ bull' : '↓ bear'}
    </span>
  )
}

function TrendBadge({ value }) {
  if (value === 'up')   return <span className="trend-badge trend-up">▲ Up</span>
  if (value === 'down') return <span className="trend-badge trend-down">▼ Down</span>
  return <span className="trend-badge trend-mixed">↔ Mixed</span>
}

function Sparkline({ data }) {
  if (!data || data.length < 2) return <span className="spark-empty">—</span>
  const min = Math.min(...data), max = Math.max(...data)
  const range = max - min || 1
  const W = 84, H = 28, P = 2
  const pts = data.map((v, i) => {
    const x = P + (i / (data.length - 1)) * (W - P * 2)
    const y = P + (1 - (v - min) / range) * (H - P * 2)
    return `${x.toFixed(1)},${y.toFixed(1)}`
  }).join(' ')
  const isUp = data[data.length - 1] >= data[0]
  return (
    <svg width={W} height={H} className="spark-svg">
      <polyline points={pts} fill="none" strokeWidth="1.5"
        stroke={isUp ? 'var(--green)' : 'var(--red)'}
        strokeLinejoin="round" strokeLinecap="round" />
    </svg>
  )
}

function W52Bar({ price, high, low }) {
  const range = high - low
  if (!range) return null
  const pct = Math.min(Math.max((price - low) / range, 0), 1) * 100
  return (
    <div className="w52-bar-wrap">
      <div className="w52-bar-track">
        <div className="w52-bar-fill" style={{ width: `${pct}%` }} />
      </div>
    </div>
  )
}

// ── Row cell (extracted to keep table JSX readable) ───────────────────────────

function RowCell({ col, row }) {
  const { id } = col

  if (id === 'price')   return <td className="scr-td scr-td--num">{row.price != null ? `$${row.price.toFixed(2)}` : '—'}</td>
  if (id === 'change')  return <td className="scr-td scr-td--num" style={chgStyle(row.change)}>{row.change != null ? `${row.change > 0 ? '+' : ''}${row.change.toFixed(2)}` : '—'}</td>

  if (id === 'chg_pct') return (
    <td className="scr-td scr-td--num">
      {row.change_pct != null
        ? <span className="chg-pct-badge" style={chgStyle(row.change_pct)}>
            {row.change_pct > 0 ? '+' : ''}{row.change_pct.toFixed(2)}%
          </span>
        : '—'}
    </td>
  )

  if (id === 'volume')  return <td className="scr-td scr-td--num">{fmtVol(row.volume)}</td>

  if (id === 'rvol') return (
    <td className="scr-td scr-td--num">
      {row.rvol != null
        ? <span className={`rvol-badge ${row.rvol >= 2 ? 'rvol-hot' : row.rvol >= 1.5 ? 'rvol-warm' : ''}`}>
            {row.rvol.toFixed(1)}×
          </span>
        : '—'}
    </td>
  )

  if (id === 'hl') return (
    <td className="scr-td scr-td--num scr-td--hl">
      <span style={{ color: 'var(--green)' }}>{row.high?.toFixed(2) ?? '—'}</span>
      <span className="scr-sep"> / </span>
      <span style={{ color: 'var(--red)' }}>{row.low?.toFixed(2) ?? '—'}</span>
    </td>
  )

  if (id === 'bid_ask') return (
    <td className="scr-td scr-td--num">
      {row.bid?.toFixed(2) ?? '—'}<span className="scr-sep"> × </span>{row.ask?.toFixed(2) ?? '—'}
    </td>
  )

  if (id === 'w52') return (
    <td className="scr-td scr-td--num">
      {row.pct_from_52h != null
        ? <span style={chgStyle(row.pct_from_52h)}>{row.pct_from_52h > 0 ? '+' : ''}{row.pct_from_52h.toFixed(1)}%</span>
        : '—'}
      {row.week_52_high != null && row.week_52_low != null && row.price != null &&
        <W52Bar price={row.price} high={row.week_52_high} low={row.week_52_low} />}
    </td>
  )

  if (id === 'rsi')   return <td className="scr-td scr-td--num" style={rsiStyle(row.rsi)}>{row.rsi?.toFixed(0) ?? '—'}</td>
  if (id === 'atr')   return <td className="scr-td scr-td--num">{row.atr != null ? `$${row.atr.toFixed(2)}` : '—'}</td>
  if (id === '9ema')  return <td className="scr-td"><LevelPill value={row.price_vs_9ema} /></td>
  if (id === '20ema') return <td className="scr-td"><LevelPill value={row.price_vs_20ema} /></td>
  if (id === '50sma') return <td className="scr-td"><LevelPill value={row.price_vs_50sma} /></td>
  if (id === '200sma')return <td className="scr-td"><LevelPill value={row.price_vs_200sma} /></td>
  if (id === 'macd')  return <td className="scr-td"><MacdPill value={row.macd_signal} /></td>
  if (id === 'trend') return <td className="scr-td"><TrendBadge value={row.trend} /></td>

  if (id === 'spark') return (
    <td className="scr-td scr-td--spark"><Sparkline data={row.sparkline} /></td>
  )

  return <td className="scr-td scr-td--muted">—</td>
}

// ── Main Screener component ───────────────────────────────────────────────────

export default function Screener({ watchlist, onScanSelected, portfolioSymbols = [] }) {
  const { tickers, setTickers, addMany: hookAddMany, remove: hookRemove, clear: hookClear } = useScreenerTickers()
  const [addInput, setAddInput]       = useState('')
  const [data, setData]               = useState([])
  const [loading, setLoading]         = useState(false)
  const [error, setError]             = useState(null)
  const [sort, setSort]               = useState({ col: 'chg_pct', asc: false })
  const [autoRefresh, setAutoRefresh] = useState(false)
  const [countdown, setCountdown]     = useState(0)
  const [lastFetch, setLastFetch]     = useState(null)
  const [flashMap, setFlashMap]       = useState({})
  const [hiddenCols, setHiddenCols]   = useState(DEFAULT_HIDDEN)
  const [showColMenu, setShowColMenu] = useState(false)
  const [selected, setSelected]       = useState(new Set())

  const prevPricesRef = useRef({})
  const fetchDataRef  = useRef(null)
  const timerRef      = useRef(null)

  const fetchData = useCallback(async () => {
    if (!tickers.length) return
    setLoading(true)
    setError(null)
    try {
      const res = await fetch('/screener', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ tickers, include_technicals: true }),
      })
      const json = await res.json()
      if (!res.ok) throw new Error(json.detail || `HTTP ${res.status}`)
      const rows = json.rows || []

      // Flash detection
      const flash = {}
      rows.forEach(r => {
        const prev = prevPricesRef.current[r.ticker]
        if (prev != null && r.price != null) {
          if (r.price > prev) flash[r.ticker] = 'up'
          else if (r.price < prev) flash[r.ticker] = 'down'
        }
        prevPricesRef.current[r.ticker] = r.price
      })
      setFlashMap(flash)
      setTimeout(() => setFlashMap({}), 1200)

      setData(rows)
      setLastFetch(new Date())
    } catch (e) {
      setError(e.message)
    } finally {
      setLoading(false)
    }
  }, [tickers])

  useEffect(() => { fetchDataRef.current = fetchData }, [fetchData])

  // Auto-refresh countdown loop
  useEffect(() => {
    if (!autoRefresh) { clearInterval(timerRef.current); setCountdown(0); return }
    setCountdown(REFRESH_SECS)
    timerRef.current = setInterval(() => {
      setCountdown(n => {
        if (n <= 1) { fetchDataRef.current?.(); return REFRESH_SECS }
        return n - 1
      })
    }, 1000)
    return () => clearInterval(timerRef.current)
  }, [autoRefresh])

  // Ticker management
  function addTickers() {
    const parsed = addInput.split(/[\s,]+/).map(t => t.trim().toUpperCase()).filter(Boolean)
    hookAddMany(parsed)
    setAddInput('')
  }

  function removeTicker(t) {
    hookRemove(t)
    setData(prev => prev.filter(r => r.ticker !== t))
    setSelected(prev => { const n = new Set(prev); n.delete(t); return n })
  }

  function importWatchlist() {
    if (!watchlist?.tickers?.length) return
    hookAddMany(watchlist.tickers)
  }

  function importPortfolio() {
    hookAddMany(portfolioSymbols)
  }

  // Sort
  const colMap      = Object.fromEntries(ALL_COLS.map(c => [c.id, c]))
  const visibleCols = ALL_COLS.filter(c => !hiddenCols.has(c.id))

  const sorted = [...data].sort((a, b) => {
    const fn = colMap[sort.col]?.sort
    if (!fn) return 0
    const va = fn(a) ?? -Infinity, vb = fn(b) ?? -Infinity
    if (typeof va === 'string') return sort.asc ? va.localeCompare(vb) : vb.localeCompare(va)
    return sort.asc ? va - vb : vb - va
  })

  function toggleSort(colId) {
    setSort(s => s.col === colId ? { col: colId, asc: !s.asc } : { col: colId, asc: false })
  }

  // Selection
  function toggleSel(t) {
    setSelected(prev => { const n = new Set(prev); n.has(t) ? n.delete(t) : n.add(t); return n })
  }

  function toggleSelAll() {
    setSelected(selected.size === sorted.length && sorted.length > 0
      ? new Set() : new Set(sorted.map(r => r.ticker)))
  }

  const pending = tickers.filter(t => !data.find(r => r.ticker === t))

  return (
    <div className="screener">

      {/* ── Toolbar ── */}
      <div className="scr-toolbar">
        <div className="scr-add-row">
          <input
            className="scr-add-input"
            type="text"
            value={addInput}
            onChange={e => setAddInput(e.target.value)}
            onKeyDown={e => e.key === 'Enter' && addTickers()}
            placeholder="Add symbols…  AAPL TSLA MSFT"
            spellCheck={false}
          />
          <button className="scr-btn scr-btn--primary" onClick={addTickers}>Add</button>
          <button className="scr-btn scr-btn--ghost" onClick={importWatchlist}
            disabled={!watchlist?.tickers?.length} title="Import watchlist tickers">
            ☆ Watchlist
          </button>
          <button className="scr-btn scr-btn--ghost" onClick={importPortfolio}
            disabled={!portfolioSymbols.length}
            title="Import portfolio positions">
            ⊞ Portfolio
          </button>
        </div>

        <div className="scr-ctrl-row">
          {selected.size > 0 && (
            <>
              <button className="scr-btn scr-btn--scan" onClick={() => onScanSelected?.([...selected])}>
                ⚡ Scan {selected.size}
              </button>
              <button className="scr-btn scr-btn--wl"
                onClick={() => { watchlist?.addMany([...selected]); setSelected(new Set()) }}
                title="Add selected to watchlist">
                ★ Watchlist
              </button>
            </>
          )}
          <button className="scr-btn scr-btn--primary" onClick={fetchData}
            disabled={loading || !tickers.length}>
            {loading ? <span className="scr-spin">⟳</span> : '⟳'} Refresh
          </button>
          <button
            className={`scr-btn ${autoRefresh ? 'scr-btn--auto-on' : 'scr-btn--ghost'}`}
            onClick={() => setAutoRefresh(v => !v)}
            title="Auto-refresh every 30 s"
          >
            ⏱ {autoRefresh ? `${countdown}s` : 'Auto'}
          </button>

          <div className="scr-col-wrap">
            <button className="scr-btn scr-btn--ghost" onClick={() => setShowColMenu(v => !v)}>
              ⚙ Columns
            </button>
            {showColMenu && (
              <div className="scr-col-menu" onMouseLeave={() => setShowColMenu(false)}>
                <div className="scr-col-title">Show / hide columns</div>
                {ALL_COLS.map(c => (
                  <label key={c.id} className="scr-col-item">
                    <input type="checkbox" checked={!hiddenCols.has(c.id)}
                      onChange={() => setHiddenCols(prev => {
                        const n = new Set(prev); n.has(c.id) ? n.delete(c.id) : n.add(c.id); return n
                      })} />
                    {c.label}
                  </label>
                ))}
              </div>
            )}
          </div>
        </div>
      </div>

      {/* ── Meta bar ── */}
      {tickers.length > 0 && (
        <div className="scr-meta">
          {tickers.length} symbol{tickers.length !== 1 ? 's' : ''}
          {lastFetch && <> · {lastFetch.toLocaleTimeString()}</>}
          {autoRefresh && <span className="scr-meta-live"> · Live ●</span>}
          {loading && <span className="scr-meta-loading"> · Fetching…</span>}
        </div>
      )}

      {error && <div className="error-banner">Error: {error}</div>}

      {/* ── Empty state ── */}
      {tickers.length === 0 && (
        <div className="scr-empty">
          <div className="scr-empty-icon">📊</div>
          <p className="scr-empty-title">Nothing to screen yet</p>
          <p className="scr-empty-hint">
            Add symbols above or import from your Watchlist / Portfolio.<br />
            Shows live price, volume, RVOL, RSI, MACD, EMAs/SMAs,
            52W range, ATR, and a 30-day sparkline.
          </p>
        </div>
      )}

      {/* ── Table ── */}
      {tickers.length > 0 && (
        <div className="scr-table-wrap">
          <table className="scr-table">
            <thead>
              <tr>
                <th className="scr-th scr-th--cb">
                  <input type="checkbox"
                    checked={selected.size === sorted.length && sorted.length > 0}
                    onChange={toggleSelAll} />
                </th>
                <th className="scr-th scr-th--sym">Symbol</th>
                {visibleCols.map(c => (
                  <th
                    key={c.id}
                    className={`scr-th ${c.sort ? 'scr-th--sortable' : ''} ${sort.col === c.id ? 'scr-th--active' : ''}`}
                    onClick={() => c.sort && toggleSort(c.id)}
                  >
                    {c.label}
                    {c.sort && (
                      <span className="scr-sort-arrow">
                        {sort.col === c.id ? (sort.asc ? ' ▲' : ' ▼') : ' ⇅'}
                      </span>
                    )}
                  </th>
                ))}
                <th className="scr-th scr-th--act" />
              </tr>
            </thead>
            <tbody>
              {sorted.map(row => {
                const flash = flashMap[row.ticker]
                const isSel = selected.has(row.ticker)
                const inWL  = watchlist?.has(row.ticker)
                return (
                  <tr
                    key={row.ticker}
                    className={`scr-row ${isSel ? 'scr-row--sel' : ''} ${flash ? `scr-row--flash-${flash}` : ''}`}
                    onClick={() => toggleSel(row.ticker)}
                  >
                    <td className="scr-td scr-td--cb" onClick={e => e.stopPropagation()}>
                      <input type="checkbox" checked={isSel} onChange={() => toggleSel(row.ticker)} />
                    </td>
                    <td className="scr-td scr-td--sym">
                      <span className="scr-sym">{row.ticker}</span>
                      {row.description && <span className="scr-co">{row.description}</span>}
                    </td>
                    {visibleCols.map(c => <RowCell key={c.id} col={c} row={row} />)}
                    <td className="scr-td scr-td--act" onClick={e => e.stopPropagation()}>
                      <button
                        className={`wl-star wl-star--sm ${inWL ? 'wl-star--active' : ''}`}
                        onClick={() => inWL ? watchlist?.remove(row.ticker) : watchlist?.add(row.ticker)}
                        title={inWL ? 'Remove from watchlist' : 'Add to watchlist'}
                      >{inWL ? '★' : '☆'}</button>
                      <button className="scr-del" onClick={() => removeTicker(row.ticker)}>×</button>
                    </td>
                  </tr>
                )
              })}

              {/* Pending (added but not yet fetched) */}
              {pending.map(t => (
                <tr key={t} className="scr-row scr-row--pending">
                  <td className="scr-td scr-td--cb" />
                  <td className="scr-td scr-td--sym">
                    <span className="scr-sym">{t}</span>
                    <span className="scr-co scr-co--hint">hit Refresh ⟳</span>
                  </td>
                  {visibleCols.map(c => <td key={c.id} className="scr-td scr-td--muted">—</td>)}
                  <td className="scr-td scr-td--act">
                    <button className="scr-del" onClick={() => removeTicker(t)}>×</button>
                  </td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      )}
    </div>
  )
}
