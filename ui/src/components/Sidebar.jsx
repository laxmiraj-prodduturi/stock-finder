import { useState } from 'react'
import { Badge, Icon } from '../ui/kit'

// The side menu: pages grouped by purpose. Replaces the old row of tabs in the header (Nav.jsx).

export const GROUPS = [
  { label: null, items: [{ id: 'dip', label: 'Buy the Dip', icon: 'overview', meta: 'paper' }] },
  { label: 'Research', items: [
    { id: 'rankings', label: 'Stock rankings', badge: 'rankings' },
  ] },
  { label: 'Real account', items: [
    { id: 'portfolio', label: 'Portfolio' },
    { id: 'orders', label: 'Orders', live: true },
  ] },
]

export const PAGE_IDS = GROUPS.flatMap(g => g.items.map(i => i.id))

export default function Sidebar({ activePage, onNavigate, badges = {}, user, onLogout }) {
  const [open, setOpen] = useState(false)   // phone width only: the menu folds away
  const go = id => { onNavigate(id); setOpen(false) }
  return (
    <nav className={`side ${open ? '' : 'side--closed'}`} aria-label="Main">
      <div className="side-brand">
        <div className="side-logo"><Icon name="logo" size={18} /></div>
        <div className="side-name"><strong>Stock Finder</strong><span>Buy the Dip</span></div>
        <button type="button" className="k-btn k-btn--sm side-toggle" aria-expanded={open}
                aria-label={open ? 'Close menu' : 'Open menu'} onClick={() => setOpen(o => !o)}>
          <Icon name="menu" />
        </button>
      </div>

      {GROUPS.map((g, gi) => (
        <div className="side-group" key={g.label || gi}>
          {g.label && <span className="side-label">{g.label}</span>}
          {g.items.map(item => {
            const active = activePage === item.id
            return (
              <button key={item.id} type="button" className={`side-link ${active ? 'side-link--active' : ''}`}
                      aria-current={active ? 'page' : undefined} onClick={() => go(item.id)}>
                {item.icon && <Icon name={item.icon} />}
                {item.label}
                {badges[item.badge] > 0 && <span className="side-count" title="New in the top 10">{badges[item.badge]}</span>}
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
