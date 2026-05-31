import { useCallback, useEffect, useRef, useState } from 'react'

const STORAGE_KEY = 'screener-tickers'

function loadLocal() {
  try {
    const raw = localStorage.getItem(STORAGE_KEY)
    return raw ? JSON.parse(raw) : []
  } catch {
    return []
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

export function useScreenerTickers() {
  const [tickers, setTickers] = useState(loadLocal)
  const synced = useRef(false)

  useEffect(() => {
    apiFetch('/db/screener')
      .then(data => {
        const dbTickers = data.tickers ?? []
        const local = loadLocal()
        const missing = local.filter(t => !dbTickers.includes(t))
        if (missing.length) {
          return apiFetch('/db/screener', {
            method: 'POST',
            body: JSON.stringify({ tickers: missing }),
          }).then(d => d.tickers ?? dbTickers)
        }
        return dbTickers
      })
      .then(merged => {
        setTickers(merged)
        synced.current = true
      })
      .catch(() => {
        synced.current = false
      })
  }, [])

  useEffect(() => {
    localStorage.setItem(STORAGE_KEY, JSON.stringify(tickers))
  }, [tickers])

  const setAndSync = useCallback((newList) => {
    setTickers(newList)
    if (newList.length === 0) {
      apiFetch('/db/screener', { method: 'DELETE' }).catch(() => {})
    } else {
      apiFetch('/db/screener', {
        method: 'PUT',
        body: JSON.stringify({ tickers: newList }),
      }).catch(() => {})
    }
  }, [])

  const addMany = useCallback((list) => {
    const incoming = list.map(t => t.trim().toUpperCase()).filter(Boolean)
    if (!incoming.length) return
    setTickers(prev => {
      const next = [...prev]
      for (const t of incoming) if (!next.includes(t)) next.push(t)
      const merged = next
      // Sync merged list
      apiFetch('/db/screener', {
        method: 'PUT',
        body: JSON.stringify({ tickers: merged }),
      }).catch(() => {})
      return merged
    })
  }, [])

  const remove = useCallback((ticker) => {
    const t = ticker.trim().toUpperCase()
    setTickers(prev => {
      const next = prev.filter(x => x !== t)
      apiFetch(`/db/screener/${encodeURIComponent(t)}`, { method: 'DELETE' }).catch(() => {})
      return next
    })
  }, [])

  const clear = useCallback(() => {
    setTickers([])
    apiFetch('/db/screener', { method: 'DELETE' }).catch(() => {})
  }, [])

  return { tickers, setTickers: setAndSync, addMany, remove, clear }
}
