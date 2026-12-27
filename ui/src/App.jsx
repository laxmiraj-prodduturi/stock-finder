import { useEffect, useState } from 'react'
import Portfolio from './components/Portfolio'
import Orders from './components/Orders'
import BuyTheDip from './components/BuyTheDip'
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

export default function App() {
  const { user, loading: authLoading, error: authError, login, logout } = useAuth()
  const [activePage, setActivePage] = useState(loadPage)
  const watchlist = useWatchlist(user)
  const portfolio = usePortfolio(user)

  useEffect(() => {
    try { localStorage.setItem('page', activePage) } catch { /* ignore */ }
    window.scrollTo(0, 0)
  }, [activePage])

  if (authLoading) return null
  if (!user) return <Login onLogin={login} error={authError} />

  return (
    <div className="shell">
      <Sidebar activePage={activePage} onNavigate={setActivePage} user={user} onLogout={logout} />

      <main className="content">
        <div className="content-inner">
          {activePage === 'dip' && <BuyTheDip />}
          {activePage === 'portfolio' && <Portfolio watchlist={watchlist} portfolio={portfolio} />}
          {activePage === 'orders' && <Orders />}
        </div>
      </main>
    </div>
  )
}
