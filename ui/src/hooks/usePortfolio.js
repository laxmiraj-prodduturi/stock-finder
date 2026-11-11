import { useCallback, useEffect, useState } from 'react'

const EMPTY_PORTFOLIO = {
  summary: {
    marketValue: 0,
    unrealizedPL: 0,
    optionsValue: 0,
    cash: 0,
    nav: 0,
    todayPL: 0,
    asOf: null,
  },
  stocks: [],
  options: [],
  timestamp: null,
}

export function usePortfolio(user) {
  const [portfolio, setPortfolio] = useState(EMPTY_PORTFOLIO)
  const [loading, setLoading] = useState(false)
  const [error, setError] = useState(null)

  const refresh = useCallback(async () => {
    setLoading(true)
    setError(null)
    try {
      const res = await fetch('/portfolio')
      const data = await res.json()
      if (!res.ok) throw new Error(data.detail || `HTTP ${res.status}`)
      setPortfolio({
        summary: data.summary || EMPTY_PORTFOLIO.summary,
        stocks: Array.isArray(data.stocks) ? data.stocks : [],
        options: Array.isArray(data.options) ? data.options : [],
        timestamp: data.timestamp || null,
      })
    } catch (err) {
      setError(err.message)
    } finally {
      setLoading(false)
    }
  }, [])

  // Load only once logged in; reload when the logged-in user changes
  useEffect(() => {
    if (user) refresh()
  }, [user, refresh])

  return {
    ...portfolio,
    loading,
    error,
    refresh,
    symbols: portfolio.stocks.map(s => s.symbol).filter(Boolean),
  }
}
