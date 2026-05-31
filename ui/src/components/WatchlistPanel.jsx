import { useState } from 'react'

export default function WatchlistPanel({ watchlist, onScanAll, portfolioSymbols = [] }) {
  const [input, setInput] = useState('')

  function handleAdd(e) {
    e.preventDefault()
    const tokens = input.split(/[\s,]+/).filter(Boolean)
    tokens.forEach(t => watchlist.add(t))
    setInput('')
  }

  function handleKeyDown(e) {
    if (e.key === 'Enter') handleAdd(e)
  }

  const count = watchlist.tickers.length

  return (
    <aside className="watchlist-panel">
      <div className="wl-header">
        <span className="wl-title">Watchlist</span>
        {count > 0 && (
          <span className="wl-count">{count}</span>
        )}
      </div>

      <div className="wl-switcher">
        {watchlist.listNames.map(name => (
          <button
            key={name}
            type="button"
            className={`wl-list-tab ${watchlist.activeList === name ? 'wl-list-tab--active' : ''}`}
            onClick={() => watchlist.setActiveList(name)}
            title={`Switch to ${name}`}
          >
            {name}
          </button>
        ))}
      </div>

      <form className="wl-add-form" onSubmit={handleAdd}>
        <input
          type="text"
          className="wl-input"
          value={input}
          onChange={e => setInput(e.target.value)}
          onKeyDown={handleKeyDown}
          placeholder="Add tickers…"
          autoComplete="off"
          spellCheck={false}
        />
        <button type="submit" className="wl-add-btn" title="Add">+</button>
      </form>

      <div className="wl-list">
        {count === 0 ? (
          <p className="wl-empty">No tickers yet.<br />Add some above or use ☆ on results.</p>
        ) : (
          watchlist.tickers.map(ticker => (
            <div key={ticker} className="wl-row">
              <span className="wl-ticker">{ticker}</span>
              <button
                className="wl-remove-btn"
                onClick={() => watchlist.remove(ticker)}
                title={`Remove ${ticker}`}
              >
                ×
              </button>
            </div>
          ))
        )}
      </div>

      <div className="wl-actions">
        <button
          className="wl-portfolio-btn"
          onClick={() => watchlist.addMany(portfolioSymbols)}
          disabled={!portfolioSymbols.length}
          title={`Add all portfolio positions to ${watchlist.activeList}`}
        >
          + Portfolio
        </button>
      </div>

      {count > 0 && (
        <div className="wl-actions">
          <button
            className="wl-scan-btn"
            onClick={() => onScanAll(watchlist.tickers)}
          >
            Scan all ({count})
          </button>
          <button
            className="wl-clear-btn"
            onClick={watchlist.clear}
            title="Clear watchlist"
          >
            Clear
          </button>
        </div>
      )}
    </aside>
  )
}
