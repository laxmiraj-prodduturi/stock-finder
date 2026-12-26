import { useState } from 'react'
import { Badge, Dot, Icon } from '../ui/kit'

// The side menu: pages grouped by purpose. Replaces the old row of tabs in the header (Nav.jsx).

export const GROUPS = [
  { label: null, items: [{ id: 'overview', label: 'Overview', icon: 'overview' }] },
  { label: 'Strategies', items: [
    { id: 'research', label: 'Trade Research', meta: 'hold', dot: true },
    { id: 'dip', label: 'Buy the Dip', meta: 'dip' },
    { id: 'weekly', label: 'Weekly Picks', meta: 'swing', dot: true },
  ] },
  { label: 'Research', items: [
    { id: 'picks', label: 'Daily Picks' },
    { id: 'top50', label: 'Top 50', badge: 'top50' },
    { id: 'radar', label: 'Research radar', meta: 'live' },
    { id: 'backtests', label: 'Backtests' },
  ] },
  { label: 'Tools', items: [
    { id: 'scanner', label: 'Scanner' },
    { id: 'screener', label: 'Screener' },
    { id: 'watchlist', label: 'Watchlist' },
    { id: 'portfolio', label: 'Portfolio' },
    { id: 'orders', label: 'Orders', live: true },
  ] },
]

export const PAGE_IDS = GROUPS.flatMap(g => g.items.map(i => i.id)).concat(['performance'])

export default function Sidebar({ activePage, onNavigate, badges = {}, status = {}, user, onLogout }) {
  const [open, setOpen] = useState(false)   // phone width only: the menu folds away
  const go = id => { onNavigate(id); setOpen(false) }
  return (
    <nav className={`side ${open ? '' : 'side--closed'}`} aria-label="Main">
      <div className="side-brand">
        <div className="side-logo"><Icon name="logo" size={18} /></div>
        <div className="side-name"><strong>Stock Finder</strong><span>Paper trading</span></div>
        <button type="button" className="k-btn k-btn--sm side-toggle" aria-expanded={open}
                aria-label={open ? 'Close menu' : 'Open menu'} onClick={() => setOpen(o => !o)}>
          <Icon name="menu" />
        </button>
      </div>

      {GROUPS.map((g, gi) => (
        <div className="side-group" key={g.label || gi}>
          {g.label && <span className="side-label">{g.label}</span>}
          {g.items.map(item => {
            const active = activePage === item.id || (item.id === 'overview' && activePage === 'performance')
            const count = item.badge ? badges[item.badge] : 0
            return (
              <button key={item.id} type="button" className={`side-link ${active ? 'side-link--active' : ''}`}
                      aria-current={active ? 'page' : undefined} onClick={() => go(item.id)}>
                {item.icon && <Icon name={item.icon} />}
                {item.dot && <Dot kind={status[item.id] || 'neutral'} />}
                {item.label}
                {count > 0 && <span className="side-count" title="New Top 50 changes">{count}</span>}
                {item.live && <span className="side-meta"><Badge kind="live" title="Orders placed here go to your real Tradier account">LIVE</Badge></span>}
                {item.meta && <span className="side-meta">{item.meta}</span>}
              </button>
            )
          })}
        </div>
      ))}

      <div className="side-foot">
        <span className="side-user" title={user}>{user}</span>
        <button type="button" className="k-btn k-btn--sm" onClick={onLogout}><Icon name="out" />Sign out</button>
      </div>
    </nav>
  )
}
