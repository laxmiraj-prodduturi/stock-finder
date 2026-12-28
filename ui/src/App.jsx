import { useCallback, useEffect, useState } from 'react'
import Portfolio from './components/Portfolio'
import Orders from './components/Orders'
import BuyTheDip from './components/BuyTheDip'
import Rankings, { newSince, readSeen } from './components/Rankings'
import Sidebar, { PAGE_IDS } from './components/Sidebar'
import './ui/kit.css'
import Login from './components/Login'
import { useWatchlist } from './hooks/useWatchlist'
import { usePortfolio } from './hooks/usePortfolio'
import { useAuth } from './hooks/useAuth'

function loadPage() {
  try {
    const p = localStorage.getItem('page')
    return PAGE_IDS.includes(p) ? p : 'dip'
  } catch { return 'dip' }
}

/** GET /rankings every 10 minutes: the rankings page and its count in the side menu. */
function useRankings(user) {
  const [data, setData] = useState(null)
  const [error, setError] = useState(null)
  const [seen, setSeen] = useState(readSeen)
  const load = useCallback(async () => {
    try {
      const res = await fetch('/rankings')
      if (!res.ok) throw new Error(`HTTP ${res.status}`)
      setData(await res.json()); setError(null)
    } catch (e) { setError(String(e.message || e)) }
  }, [])
  useEffect(() => {
    if (!user) return undefined
    load()
    const t = setInterval(load, 600_000)
    return () => clearInterval(t)
  }, [user, load])
  // before the first visit, count today's entrants
  const count = !data?.ready ? 0 : seen ? newSince(data, seen).length : data.entered.length
  return { data, error, count, setSeen }
}

export default function App() {
  const { user, loading: authLoading, error: authError, login, logout } = useAuth()
  const [activePage, setActivePage] = useState(loadPage)
  const watchlist = useWatchlist(user)
  const portfolio = usePortfolio(user)
  const rankings = useRankings(user)

  useEffect(() => {
    try { localStorage.setItem('page', activePage) } catch { /* ignore */ }
    window.scrollTo(0, 0)
  }, [activePage])

  if (authLoading) return null
  if (!user) return <Login onLogin={login} error={authError} />

  return (
    <div className="shell">
      <Sidebar activePage={activePage} onNavigate={setActivePage} user={user} onLogout={logout}
               badges={{ rankings: rankings.count }} />

      <main className="content">
        <div className="content-inner">
          {activePage === 'dip' && <BuyTheDip />}
          {activePage === 'rankings' && <Rankings data={rankings.data} error={rankings.error} onSeen={rankings.setSeen} />}
          {activePage === 'portfolio' && <Portfolio watchlist={watchlist} portfolio={portfolio} />}
          {activePage === 'orders' && <Orders />}
        </div>
      </main>
    </div>
  )
}
