const TABS = [
  { id: 'autopilot', label: '⚡ AutoPilot' },
  { id: 'picks',     label: '🎯 Daily Pick' },
  { id: 'top50',     label: '🏆 Top 50' },
  { id: 'research',  label: '🔎 Trade Research' },
  { id: 'weekly',    label: '📅 Weekly Picks' },
  { id: 'performance', label: '📈 Performance' },
  { id: 'portfolio', label: 'Portfolio' },
  { id: 'watchlist', label: 'Watchlist' },
  { id: 'screener',  label: 'Screener' },
  { id: 'scanner',   label: 'Scanner' },
  { id: 'orders',    label: 'Orders' },
]

export default function Nav({ activePage, onNavigate, badges = {} }) {
  return (
    <nav className="app-nav">
      {TABS.map(t => (
        <button
          key={t.id}
          className={`nav-tab ${activePage === t.id ? 'nav-tab--active' : ''}`}
          onClick={() => onNavigate(t.id)}
        >
          {t.label}
          {badges[t.id] > 0 && (
            <span className="nav-badge" title="New Top 50 changes">{badges[t.id]}</span>
          )}
        </button>
      ))}
    </nav>
  )
}
