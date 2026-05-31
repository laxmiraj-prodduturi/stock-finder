const TABS = [
  { id: 'autopilot', label: '⚡ AutoPilot' },
  { id: 'picks',     label: '🎯 Daily Pick' },
  { id: 'portfolio', label: 'Portfolio' },
  { id: 'watchlist', label: 'Watchlist' },
  { id: 'screener',  label: 'Screener' },
  { id: 'scanner',   label: 'Scanner' },
  { id: 'orders',    label: 'Orders' },
]

export default function Nav({ activePage, onNavigate }) {
  return (
    <nav className="app-nav">
      {TABS.map(t => (
        <button
          key={t.id}
          className={`nav-tab ${activePage === t.id ? 'nav-tab--active' : ''}`}
          onClick={() => onNavigate(t.id)}
        >
          {t.label}
        </button>
      ))}
    </nav>
  )
}
