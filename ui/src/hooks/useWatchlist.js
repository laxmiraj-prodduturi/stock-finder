import { useCallback, useEffect, useRef, useState } from 'react'

const STORAGE_KEY = 'stock-finder-watchlist'
const LISTS_STORAGE_KEY = 'stock-finder-watchlists'
const ACTIVE_LIST_STORAGE_KEY = 'stock-finder-active-watchlist'
const DEFAULT_LIST = 'Default'
const INTRADAY_LIST = 'Intraday Quality'
const INTRADAY_TICKERS = ['AMD', 'META', 'AMZN', 'MSFT', 'GOOGL', 'NFLX', 'COIN', 'MSTR', 'MU', 'SMCI']

function uniqueTickers(list) {
  return [...new Set(list.map(t => t.trim().toUpperCase()).filter(Boolean))]
}

function loadLocal() {
  try {
    const raw = localStorage.getItem(STORAGE_KEY)
    return raw ? uniqueTickers(JSON.parse(raw)) : []
  } catch {
    return []
  }
}

function baseLists() {
  return {
    [DEFAULT_LIST]: loadLocal(),
    [INTRADAY_LIST]: INTRADAY_TICKERS,
  }
}

function loadLists() {
  try {
    const raw = localStorage.getItem(LISTS_STORAGE_KEY)
    const parsed = raw ? JSON.parse(raw) : {}
    return {
      ...baseLists(),
      ...Object.fromEntries(
        Object.entries(parsed).map(([name, list]) => [name, uniqueTickers(Array.isArray(list) ? list : [])])
      ),
      [INTRADAY_LIST]: uniqueTickers([...(parsed[INTRADAY_LIST] ?? []), ...INTRADAY_TICKERS]),
    }
  } catch {
    return baseLists()
  }
}

function loadActiveList() {
  try {
    return localStorage.getItem(ACTIVE_LIST_STORAGE_KEY) || DEFAULT_LIST
  } catch {
    return DEFAULT_LIST
  }
}

async function apiFetch(path, opts = {}) {
  const res = await fetch(path, {
    headers: { 'Content-Type': 'application/json' },
    ...opts,
  })
  if (!res.ok) throw new Error(`HTTP ${res.status}`)
  return res.json()
}

export function useWatchlist(user) {
  const [lists, setLists] = useState(loadLists)
  const [activeList, setActiveListState] = useState(loadActiveList)
  const synced = useRef(false)
  const tickers = lists[activeList] ?? []

  // Once logged in: load from DB, fall back to localStorage
  useEffect(() => {
    if (!user) return
    apiFetch('/db/watchlist')
      .then(data => {
        const dbTickers = data.tickers ?? []
        // Merge localStorage items that aren't in DB yet (offline adds)
        const local = lists[DEFAULT_LIST] ?? loadLocal()
        const missing = local.filter(t => !dbTickers.includes(t))
        if (missing.length) {
          return apiFetch('/db/watchlist', {
            method: 'POST',
            body: JSON.stringify({ tickers: missing }),
          }).then(d => d.tickers ?? dbTickers)
        }
        return dbTickers
      })
      .then(merged => {
        setLists(prev => ({ ...prev, [DEFAULT_LIST]: uniqueTickers(merged) }))
        synced.current = true
      })
      .catch(() => {
        // API unavailable — keep local state, mark unsynced
        synced.current = false
      })
  }, [user])

  // Keep localStorage in sync as fallback
  useEffect(() => {
    localStorage.setItem(LISTS_STORAGE_KEY, JSON.stringify(lists))
    localStorage.setItem(STORAGE_KEY, JSON.stringify(lists[DEFAULT_LIST] ?? []))
  }, [lists])

  useEffect(() => {
    localStorage.setItem(ACTIVE_LIST_STORAGE_KEY, activeList)
  }, [activeList])

  const setActiveList = useCallback((name) => {
    setLists(prev => prev[name] ? prev : { ...prev, [name]: [] })
    setActiveListState(name)
  }, [])

  const add = useCallback((ticker) => {
    const t = ticker.trim().toUpperCase()
    if (!t) return
    setLists(prev => {
      const current = prev[activeList] ?? []
      return current.includes(t) ? prev : { ...prev, [activeList]: [...current, t] }
    })
    if (activeList === DEFAULT_LIST) {
      apiFetch('/db/watchlist', {
        method: 'POST',
        body: JSON.stringify({ tickers: [t] }),
      }).catch(() => {})
    }
  }, [activeList])

  const addMany = useCallback((list) => {
    const incoming = uniqueTickers(list)
    if (!incoming.length) return
    setLists(prev => {
      const next = [...(prev[activeList] ?? [])]
      for (const t of incoming) if (!next.includes(t)) next.push(t)
      return { ...prev, [activeList]: next }
    })
    if (activeList === DEFAULT_LIST) {
      apiFetch('/db/watchlist', {
        method: 'POST',
        body: JSON.stringify({ tickers: incoming }),
      }).catch(() => {})
    }
  }, [activeList])

  const remove = useCallback((ticker) => {
    const t = ticker.trim().toUpperCase()
    setLists(prev => ({ ...prev, [activeList]: (prev[activeList] ?? []).filter(x => x !== t) }))
    if (activeList === DEFAULT_LIST) {
      apiFetch(`/db/watchlist/${encodeURIComponent(t)}`, { method: 'DELETE' }).catch(() => {})
    }
  }, [activeList])

  const clear = useCallback(() => {
    setLists(prev => ({ ...prev, [activeList]: [] }))
    if (activeList === DEFAULT_LIST) {
      apiFetch('/db/watchlist', { method: 'DELETE' }).catch(() => {})
    }
  }, [activeList])

  const has = useCallback((ticker) => {
    return tickers.includes(ticker.trim().toUpperCase())
  }, [tickers])

  return {
    tickers,
    lists,
    listNames: Object.keys(lists),
    activeList,
    setActiveList,
    add,
    addMany,
    remove,
    clear,
    has,
  }
}
