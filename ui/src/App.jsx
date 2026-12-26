import { useState, useEffect, useRef, useCallback } from 'react'
import ScanForm from './components/ScanForm'
import ResultsPanel from './components/ResultsPanel'
import WatchlistPanel from './components/WatchlistPanel'
import Portfolio from './components/Portfolio'
import Screener from './components/Screener'
import WatchlistScreener from './components/WatchlistScreener'
import Orders from './components/Orders'
import DailyPicks from './components/DailyPicks'
import Top50 from './components/Top50'
import TradeResearch from './components/TradeResearch'
import Performance from './components/Performance'
import WeeklyPicks from './components/WeeklyPicks'
import Sidebar, { PAGE_IDS } from './components/Sidebar'
import Overview from './components/Overview'
import ResearchRadar from './components/ResearchRadar'
import Backtests from './components/Backtests'
import BuyTheDip from './components/BuyTheDip'
import { PageHeader } from './ui/kit'
import './ui/kit.css'
import Login from './components/Login'
import { useWatchlist } from './hooks/useWatchlist'
import { usePortfolio } from './hooks/usePortfolio'
import { useAuth } from './hooks/useAuth'
import { useTop50Alerts } from './hooks/useTop50Alerts'

const DEFAULT_SETTINGS = {
  mode: 'intraday',
  include_news: true,
  max_top_picks: 3,
  gates: { min_rvol: 1.5, min_atr: 0.5, min_volume: 500000, min_price: 5.0 },
}

function loadAgentMode() {
  try { return localStorage.getItem('agent-mode') === 'true' } catch { return false }
}

function loadPage() {
  try {
    const p = localStorage.getItem('page')
    return PAGE_IDS.includes(p) ? p : 'overview'
  } catch { return 'overview' }
}

/** GET /overview every 2 minutes: the home page's data and the side menu's status dots. */
function useOverview(user) {
  const [data, setData] = useState(null)
  const [error, setError] = useState(null)
  const load = useCallback(async () => {
    try {
      const res = await fetch('/overview')
      if (!res.ok) throw new Error(`HTTP ${res.status}`)
      setData(await res.json()); setError(null)
    } catch (e) { setError(String(e.message || e)) }
  }, [])
  useEffect(() => {
    if (!user) return undefined
    load()
    const t = setInterval(load, 120_000)
    return () => clearInterval(t)
  }, [user, load])
  return { data, error }
}

function strategyStatus(o) {
  if (!o) return {}
  const latest = o.accounts?.weekly?.latest
  return {
    research: o.accounts?.trade_research?.started ? 'good' : 'neutral',
    weekly: !latest ? 'neutral' : latest.stand_down ? 'warn' : 'good',
  }
}

function AgentToggle({ active, onChange }) {
  return (
    <div className="agent-global-wrap" title={active ? 'AI Agent ON — all scans use Claude Haiku' : 'Rules mode — fast, free, no API needed'}>
      <button
        className={`agent-global-btn ${!active ? 'agent-global-btn--active' : ''}`}
        onClick={() => onChange(false)}
      >
        Rules
      </button>
      <button
        className={`agent-global-btn agent-global-btn--ai ${active ? 'agent-global-btn--ai-active' : ''}`}
        onClick={() => onChange(true)}
      >
        ✦ AI Agent
      </button>
    </div>
  )
}

export default function App() {
  const { user, loading: authLoading, error: authError, login, logout } = useAuth()
  const [activePage, setActivePage]   = useState(loadPage)
  const [tickerInput, setTickerInput] = useState('AAPL TSLA NVDA')
  const [lastSettings, setLastSettings] = useState(DEFAULT_SETTINGS)
  const [result, setResult]           = useState(null)
  const [loading, setLoading]         = useState(false)
  const [error, setError]             = useState(null)
  const [agentMode, setAgentMode]     = useState(loadAgentMode)
  const [monitor, setMonitor]         = useState({ active: false, lastUpdate: null, tickers: [], error: null })
  const streamRef = useRef(null)
  const watchlist = useWatchlist(user)
  const portfolio = usePortfolio(user)
  const top50Alerts = useTop50Alerts(user)
  const overview = useOverview(user)

  useEffect(() => {
    try { localStorage.setItem('page', activePage) } catch { /* ignore */ }
    window.scrollTo(0, 0)
  }, [activePage])

  // Persist agent mode across sessions
  useEffect(() => {
    try { localStorage.setItem('agent-mode', agentMode) } catch { /* ignore */ }
  }, [agentMode])

  async function runScan(payload) {
    setLoading(true)
    setError(null)
    setResult(null)
    try {
      const res = await fetch('/scan', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify(payload),
      })
      const data = await res.json()
      if (!res.ok) throw new Error(data.detail || `HTTP ${res.status}`)
      setResult(data)
    } catch (err) {
      setError(err.message)
    } finally {
      setLoading(false)
    }
  }

  function stopMonitor() {
    streamRef.current?.close()
    streamRef.current = null
    setMonitor(prev => ({ ...prev, active: false }))
  }

  function buildStreamUrl(payload) {
    const params = new URLSearchParams()
    params.set('tickers', payload.tickers.join(','))
    params.set('mode', payload.mode)
    params.set('interval_seconds', '120')
    params.set('max_top_picks', String(payload.max_top_picks ?? 3))
    params.set('output_limit', String(payload.output_limit ?? 10))
    params.set('include_news', String(payload.include_news ?? true))
    if (payload.gates) {
      params.set('min_rvol', String(payload.gates.min_rvol))
      params.set('min_atr', String(payload.gates.min_atr))
      params.set('min_volume', String(payload.gates.min_volume))
      params.set('min_price', String(payload.gates.min_price))
    }
    return `/scan/stream?${params.toString()}`
  }

  function startMonitor(payload) {
    stopMonitor()
    setError(null)
    setResult(null)
    setActivePage('scanner')

    const source = new EventSource(buildStreamUrl(payload))
    streamRef.current = source
    setMonitor({ active: true, lastUpdate: null, tickers: payload.tickers, error: null })

    source.addEventListener('status', event => {
      const data = JSON.parse(event.data)
      setMonitor(prev => ({ ...prev, active: true, tickers: data.tickers ?? prev.tickers, error: null }))
    })

    source.addEventListener('scan', event => {
      const data = JSON.parse(event.data)
      setResult(data)
      setMonitor(prev => ({
        ...prev,
        active: true,
        lastUpdate: data.stream?.completed_at || data.timestamp || new Date().toISOString(),
        error: null,
      }))
    })

    source.addEventListener('error', event => {
      let detail = 'SSE scan stream disconnected'
      try {
        if (event.data) detail = JSON.parse(event.data).detail || detail
      } catch { /* keep fallback */ }
      setMonitor(prev => ({ ...prev, error: detail }))
    })
  }

  useEffect(() => {
    return () => streamRef.current?.close()
  }, [])

  // Agent mode is suppressed for sell and trend scans (agent prompt is intraday buy-only)
  function effectiveAgent(mode) {
    return agentMode && mode !== 'sell_short' && mode !== 'exit_long' && mode !== 'trend_buy'
  }

  function handleScan(formData) {
    const { tickers, ...settings } = formData
    setLastSettings(settings)
    stopMonitor()
    return runScan({ ...formData, agent: effectiveAgent(formData.mode) })
  }

  function handleMonitor(formData) {
    const { tickers, ...settings } = formData
    setTickerInput(tickers.join(' '))
    setLastSettings(settings)
    startMonitor({ ...formData, agent: false })
  }

  function handleScanAll(tickers) {
    setTickerInput(tickers.join(' '))
    setActivePage('scanner')
    stopMonitor()
    runScan({ tickers, ...lastSettings, agent: effectiveAgent(lastSettings.mode) })
  }

  function scanSelected(tickers) {
    setTickerInput(tickers.join(' '))
    setActivePage('scanner')
    stopMonitor()
    runScan({ tickers, ...lastSettings, agent: effectiveAgent(lastSettings.mode) })
  }

  if (authLoading) return null
  if (!user) return <Login onLogin={login} error={authError} />

  const watchlistPanel = (
    <WatchlistPanel watchlist={watchlist} onScanAll={handleScanAll} portfolioSymbols={portfolio.symbols} />
  )

  return (
    <div className="shell">
      <Sidebar activePage={activePage} onNavigate={setActivePage} badges={{ top50: top50Alerts }}
               status={strategyStatus(overview.data)} user={user} onLogout={logout} />

      <main className="content">
        <div className="content-inner">
          {activePage === 'overview' && (
            <Overview data={overview.data} error={overview.error} onNavigate={setActivePage} />
          )}
          {activePage === 'picks' && (
            <DailyPicks />
          )}
          {activePage === 'top50' && (
            <Top50 />
          )}
          {activePage === 'research' && (
            <TradeResearch />
          )}
          {activePage === 'dip' && (
            <BuyTheDip />
          )}
          {activePage === 'backtests' && (
            <Backtests />
          )}
          {activePage === 'radar' && (
            <ResearchRadar />
          )}
          {activePage === 'weekly' && (
            <WeeklyPicks />
          )}
          {activePage === 'performance' && (
            <Performance />
          )}
          {activePage === 'portfolio' && (
            <Portfolio watchlist={watchlist} onScanAll={handleScanAll} portfolio={portfolio} />
          )}
          {activePage === 'watchlist' && (
            <WatchlistScreener watchlist={watchlist} onScanSelected={scanSelected} />
          )}
          {activePage === 'screener' && (
            <div className="app-layout">
              {watchlistPanel}
              <div className="app-main">
                <Screener
                  watchlist={watchlist}
                  onScanSelected={scanSelected}
                  portfolioSymbols={portfolio.symbols}
                />
              </div>
            </div>
          )}
          {activePage === 'orders' && (
            <Orders />
          )}
          {activePage === 'scanner' && (
            <>
              <PageHeader title="Scanner" subtitle="Score a list of stocks for intraday setups"
                          actions={<AgentToggle active={agentMode} onChange={setAgentMode} />} />
              <div className="app-layout">
                {watchlistPanel}
                <div className="app-main">
                  <ScanForm
                    tickerInput={tickerInput}
                    onTickerInputChange={setTickerInput}
                    onScan={handleScan}
                    onMonitor={handleMonitor}
                    loading={loading}
                    monitoring={monitor.active}
                    onStopMonitor={stopMonitor}
                    agentMode={agentMode}
                    portfolioStocks={portfolio.stocks}
                  />
                  {monitor.active && (
                    <div className="monitor-banner">
                      <span>
                        SSE monitor running every 2 min for <strong>{monitor.tickers.join(' ')}</strong>
                      </span>
                      <span>
                        Last update: {monitor.lastUpdate ? new Date(monitor.lastUpdate).toLocaleTimeString() : 'waiting…'}
                      </span>
                      {monitor.error && <span className="monitor-error">{monitor.error}</span>}
                      <button type="button" onClick={stopMonitor}>Stop</button>
                    </div>
                  )}
                  {error && <div className="error-banner">Error: {error}</div>}
                  {result && <ResultsPanel result={result} watchlist={watchlist} />}
                </div>
              </div>
            </>
          )}
        </div>
      </main>
    </div>
  )
}
