import { useState } from 'react'

const SORT_KEYS = {
  symbol: (a, b) => a.symbol.localeCompare(b.symbol),
  value:  (a, b) => b.value - a.value,
  pl:     (a, b) => b.pl - a.pl,
  plPct:  (a, b) => ((b.price - b.cost) / b.cost) - ((a.price - a.cost) / a.cost),
  todayPL:(a, b) => b.todayPL - a.todayPL,
  price:  (a, b) => b.price - a.price,
}

function fmt(n, decimals = 2) {
  return n != null ? Number(n).toFixed(decimals) : '—'
}

function fmtMoney(n) {
  if (n == null) return '—'
  const abs = Math.abs(n)
  const str = abs >= 1000
    ? abs.toLocaleString('en-US', { minimumFractionDigits: 0, maximumFractionDigits: 0 })
    : abs.toFixed(2)
  return (n < 0 ? '−$' : '$') + str
}

function fmtDate(value) {
  if (!value) return 'not loaded'
  const parsed = new Date(value)
  return Number.isNaN(parsed.getTime()) ? String(value) : parsed.toLocaleString()
}

function PLCell({ value }) {
  const color  = value > 0 ? 'var(--green)' : value < 0 ? 'var(--red)' : 'inherit'
  const prefix = value > 0 ? '+' : value < 0 ? '−' : ''
  const abs = Math.abs(value)
  const str = abs >= 1000
    ? abs.toLocaleString('en-US', { minimumFractionDigits: 0, maximumFractionDigits: 0 })
    : abs.toFixed(2)
  return <span style={{ color }}>{prefix}${str}</span>
}

function SummaryCards({ summary }) {
  const todayColor = summary.todayPL >= 0 ? 'var(--green)' : 'var(--red)'
  const plColor    = summary.unrealizedPL >= 0 ? 'var(--green)' : 'var(--red)'
  return (
    <div className="port-summary">
      <div className="port-card">
        <span className="port-card-label">Market Value</span>
        <span className="port-card-value">{fmtMoney(summary.marketValue)}</span>
      </div>
      <div className="port-card">
        <span className="port-card-label">Unrealized P&amp;L</span>
        <span className="port-card-value" style={{ color: plColor }}>+{fmtMoney(summary.unrealizedPL)}</span>
      </div>
      <div className="port-card">
        <span className="port-card-label">Today&apos;s P&amp;L</span>
        <span className="port-card-value" style={{ color: todayColor }}>+{fmtMoney(summary.todayPL)}</span>
      </div>
      <div className="port-card">
        <span className="port-card-label">Net Asset Value</span>
        <span className="port-card-value">{fmtMoney(summary.nav)}</span>
      </div>
      <div className="port-card">
        <span className="port-card-label">Cash</span>
        <span className="port-card-value" style={{ color: 'var(--red)' }}>{fmtMoney(summary.cash)}</span>
      </div>
    </div>
  )
}

function SortHeader({ label, sortKey, currentSort, onSort }) {
  const active = currentSort.key === sortKey
  const arrow  = active ? (currentSort.asc ? ' ▲' : ' ▼') : ''
  return (
    <th
      className={`port-th port-th--sortable ${active ? 'port-th--active' : ''}`}
      onClick={() => onSort(sortKey)}
    >
      {label}{arrow}
    </th>
  )
}

export default function Portfolio({ watchlist, onScanAll, portfolio }) {
  const [sort, setSort]       = useState({ key: 'value', asc: false })
  const [filter, setFilter]   = useState('')
  const [selected, setSelected] = useState(new Set())

  const summary = portfolio?.summary || {}
  const stocks = portfolio?.stocks || []
  const options = portfolio?.options || []

  function handleSort(key) {
    setSort(prev => prev.key === key ? { key, asc: !prev.asc } : { key, asc: false })
  }

  const filtered = stocks.filter(s =>
    s.symbol.toLowerCase().includes(filter.toLowerCase()) ||
    s.name.toLowerCase().includes(filter.toLowerCase())
  )

  const sorted = [...filtered].sort((a, b) => {
    const fn = SORT_KEYS[sort.key] || SORT_KEYS.value
    return sort.asc ? -fn(a, b) : fn(a, b)
  })

  const visibleSymbols = sorted.map(s => s.symbol)
  const allVisibleSelected = visibleSymbols.length > 0 && visibleSymbols.every(sym => selected.has(sym))
  const someSelected = selected.size > 0

  function toggleOne(symbol) {
    setSelected(prev => {
      const next = new Set(prev)
      next.has(symbol) ? next.delete(symbol) : next.add(symbol)
      return next
    })
  }

  function toggleAllVisible() {
    setSelected(prev => {
      const next = new Set(prev)
      if (allVisibleSelected) {
        visibleSymbols.forEach(sym => next.delete(sym))
      } else {
        visibleSymbols.forEach(sym => next.add(sym))
      }
      return next
    })
  }

  function clearSelection() {
    setSelected(new Set())
  }

  return (
    <div className="portfolio">
      <div className="port-header">
        <div>
          <h2 className="port-title">Portfolio</h2>
          <span className="port-subtitle">
            Tradier · {fmtDate(summary.asOf || portfolio?.timestamp)} · {stocks.length} stock positions
          </span>
        </div>
        <div className="port-header-actions">
          {someSelected && (
            <>
              {onScanAll && (
                <button
                  className="port-scan-btn port-scan-btn--selected"
                  onClick={() => onScanAll([...selected])}
                  title="Scan selected positions"
                >
                  Scan Selected ({selected.size})
                </button>
              )}
              <button className="port-clear-btn" onClick={clearSelection}>
                Clear
              </button>
            </>
          )}
          {onScanAll && (
            <button
              className="port-scan-btn"
              onClick={() => onScanAll(stocks.map(s => s.symbol))}
              title="Scan all portfolio positions"
              disabled={!stocks.length}
            >
              Scan All ({stocks.length})
            </button>
          )}
          <button className="port-clear-btn" onClick={portfolio?.refresh} disabled={portfolio?.loading}>
            {portfolio?.loading ? 'Refreshing…' : 'Refresh'}
          </button>
        </div>
      </div>

      {portfolio?.error && <div className="error-banner">Error: {portfolio.error}</div>}

      <SummaryCards summary={summary} />

      <div className="port-section">
        <div className="port-table-header">
          <h3 className="port-section-title">Stock Positions</h3>
          <input
            className="port-filter"
            type="text"
            placeholder="Filter…"
            value={filter}
            onChange={e => setFilter(e.target.value)}
          />
        </div>

        <div className="port-table-wrap">
          <table className="port-table">
            <thead>
              <tr>
                <th className="port-th port-th--cb">
                  <input
                    type="checkbox"
                    className="port-cb"
                    checked={allVisibleSelected}
                    onChange={toggleAllVisible}
                    title={allVisibleSelected ? 'Deselect all' : 'Select all'}
                  />
                </th>
                <th className="port-th">★</th>
                <SortHeader label="Symbol"     sortKey="symbol"  currentSort={sort} onSort={handleSort} />
                <th className="port-th port-th--name">Name</th>
                <th className="port-th port-th--num">Qty</th>
                <th className="port-th port-th--num">Cost/Sh</th>
                <SortHeader label="Current"    sortKey="price"   currentSort={sort} onSort={handleSort} />
                <SortHeader label="Mkt Value"  sortKey="value"   currentSort={sort} onSort={handleSort} />
                <SortHeader label="Unreal P&L" sortKey="pl"      currentSort={sort} onSort={handleSort} />
                <th className="port-th port-th--num">P&L %</th>
                <SortHeader label="Today"      sortKey="todayPL" currentSort={sort} onSort={handleSort} />
              </tr>
            </thead>
            <tbody>
              {portfolio?.loading && stocks.length === 0 ? (
                <tr>
                  <td className="port-td orders-empty-row" colSpan="11">Loading Tradier portfolio…</td>
                </tr>
              ) : sorted.length === 0 ? (
                <tr>
                  <td className="port-td orders-empty-row" colSpan="11">No stock positions returned by Tradier.</td>
                </tr>
              ) : sorted.map(s => {
                const plPct  = s.cost > 0 ? ((s.price - s.cost) / s.cost * 100) : null
                const inWL   = watchlist?.has(s.symbol)
                const isSelected = selected.has(s.symbol)
                return (
                  <tr
                    key={s.symbol}
                    className={`port-row ${isSelected ? 'port-row--selected' : ''}`}
                  >
                    <td className="port-td port-td--cb">
                      <input
                        type="checkbox"
                        className="port-cb"
                        checked={isSelected}
                        onChange={() => toggleOne(s.symbol)}
                      />
                    </td>
                    <td className="port-td port-td--star">
                      {watchlist && (
                        <button
                          className={`wl-star ${inWL ? 'wl-star--active' : ''}`}
                          onClick={() => inWL ? watchlist.remove(s.symbol) : watchlist.add(s.symbol)}
                          title={inWL ? `Remove ${s.symbol}` : `Add ${s.symbol}`}
                        >
                          {inWL ? '★' : '☆'}
                        </button>
                      )}
                    </td>
                    <td className="port-td port-td--symbol">{s.symbol}</td>
                    <td className="port-td port-td--name">{s.name}</td>
                    <td className="port-td port-td--num">{s.qty.toLocaleString()}</td>
                    <td className="port-td port-td--num">${fmt(s.cost)}</td>
                    <td className="port-td port-td--num">${fmt(s.price)}</td>
                    <td className="port-td port-td--num">{fmtMoney(s.value)}</td>
                    <td className="port-td port-td--num"><PLCell value={s.pl} /></td>
                    <td className="port-td port-td--num">
                      {plPct == null ? (
                        <span style={{ color: 'var(--muted)' }}>—</span>
                      ) : (
                        <span style={{ color: plPct >= 0 ? 'var(--green)' : 'var(--red)' }}>
                          {plPct >= 0 ? '+' : ''}{plPct.toFixed(1)}%
                        </span>
                      )}
                    </td>
                    <td className="port-td port-td--num"><PLCell value={s.todayPL} /></td>
                  </tr>
                )
              })}
            </tbody>
          </table>
        </div>
      </div>

      <div className="port-section">
        <h3 className="port-section-title">Options Positions</h3>
        <div className="port-table-wrap">
          <table className="port-table">
            <thead>
              <tr>
                <th className="port-th">Contract</th>
                <th className="port-th">Type</th>
                <th className="port-th port-th--num">Qty</th>
                <th className="port-th port-th--num">Strike</th>
                <th className="port-th port-th--num">Expiry</th>
                <th className="port-th port-th--num">Cost/Contr.</th>
                <th className="port-th port-th--num">Last</th>
                <th className="port-th port-th--num">Mkt Value</th>
                <th className="port-th port-th--num">Unreal P&L</th>
              </tr>
            </thead>
            <tbody>
              {options.length === 0 ? (
                <tr>
                  <td className="port-td orders-empty-row" colSpan="9">No option positions returned by Tradier.</td>
                </tr>
              ) : options.map(o => (
                <tr key={o.symbol} className="port-row">
                  <td className="port-td port-td--symbol" style={{ fontSize: '0.8rem' }}>{o.symbol}</td>
                  <td className="port-td">
                    <span className={`opt-badge ${o.type === 'long call' ? 'opt-long' : 'opt-short'}`}>
                      {o.type}
                    </span>
                  </td>
                  <td className="port-td port-td--num">{o.qty}</td>
                  <td className="port-td port-td--num">${o.strike}</td>
                  <td className="port-td port-td--num" style={{ fontSize: '0.8rem' }}>{o.expiry}</td>
                  <td className="port-td port-td--num">${fmt(o.cost)}</td>
                  <td className="port-td port-td--num">${fmt(o.price)}</td>
                  <td className="port-td port-td--num">{fmtMoney(o.value)}</td>
                  <td className="port-td port-td--num"><PLCell value={o.pl} /></td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      </div>
    </div>
  )
}
