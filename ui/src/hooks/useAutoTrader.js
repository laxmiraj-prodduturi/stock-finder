import { useCallback, useEffect, useRef, useState } from 'react'

const BASE = ''

async function apiFetch(path, options) {
  const res = await fetch(BASE + path, options)
  const text = await res.text()
  let data
  try { data = text ? JSON.parse(text) : {} } catch { data = { error: text } }
  if (!res.ok) {
    const msg = data?.detail?.message || (typeof data?.detail === 'string' ? data.detail : null) || `HTTP ${res.status}`
    throw Object.assign(new Error(msg), { status: res.status, data })
  }
  return data
}

const INIT_STATUS = {
  running: false, symbols: [], profit_target: '0.10', stop_loss: '0.50',
  quantity: 100, min_scalp_score: 70, within_session: false, eod_flattened: false,
  active_positions: 0, pending_entries: 0, session_start: '09:30', session_end: '15:55',
}

const INIT_RISK = {
  kill_switch: { enabled: false, reason: '' },
  daily_pnl: 0, daily_loss_remaining: 300,
  open_orders: 0, trades_today: 0, trades_remaining: 20,
  config: { max_daily_loss: 300, max_trades_per_day: 20 },
}

export function useAutoTrader() {
  const [status, setStatus]         = useState(INIT_STATUS)
  const [positions, setPositions]   = useState({ active: [], pending: [], closed: [], attention: [] })
  const [risk, setRisk]             = useState(INIT_RISK)
  const [journal, setJournal]       = useState([])
  const [loading, setLoading]       = useState(false)
  const [error, setError]           = useState(null)
  const [serverReady, setServerReady] = useState(null) // null=unknown, true, false

  const timers = useRef([])

  // ── Fetchers ────────────────────────────────────────────────

  const fetchStatus = useCallback(async () => {
    try {
      const data = await apiFetch('/auto/session/status')
      setStatus(data)
      setServerReady(true)
    } catch (err) {
      if (err.status === 404 || err.status === 0) setServerReady(false)
    }
  }, [])

  const fetchPositions = useCallback(async () => {
    if (!serverReady) return
    try {
      const [active, pending, closed, attention] = await Promise.all([
        apiFetch('/auto/positions?status=active'),
        apiFetch('/auto/positions?status=pending_fill'),
        apiFetch('/auto/positions?status=closed'),
        apiFetch('/auto/positions?status=attention'),
      ])
      setPositions({
        active:  active.positions  || [],
        pending: pending.positions || [],
        closed:  closed.positions  || [],
        attention: attention.positions || [],
      })
    } catch { /* non-fatal */ }
  }, [serverReady])

  const fetchRisk = useCallback(async () => {
    try {
      const data = await apiFetch('/risk/status')
      setRisk(data)
    } catch { /* non-fatal */ }
  }, [])

  const fetchJournal = useCallback(async () => {
    try {
      const data = await apiFetch('/risk/journal?limit=50')
      setJournal(data.events || [])
    } catch { /* non-fatal */ }
  }, [])

  // ── Polling ─────────────────────────────────────────────────

  useEffect(() => {
    fetchStatus()
    fetchRisk()
    fetchJournal()

    const t1 = setInterval(fetchStatus,  5_000)
    const t2 = setInterval(fetchRisk,   15_000)
    const t3 = setInterval(fetchJournal, 5_000)
    timers.current = [t1, t2, t3]
    return () => timers.current.forEach(clearInterval)
  }, [fetchStatus, fetchRisk, fetchJournal])

  useEffect(() => {
    fetchPositions()
    const t = setInterval(fetchPositions, 5_000)
    return () => clearInterval(t)
  }, [fetchPositions])

  // ── Actions ─────────────────────────────────────────────────

  async function startSession(form) {
    setLoading(true)
    setError(null)
    try {
      const data = await apiFetch('/auto/session/start', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify(form),
      })
      setStatus(data)
      await Promise.all([fetchPositions(), fetchRisk(), fetchJournal()])
    } catch (err) {
      setError(err.message)
    } finally {
      setLoading(false)
    }
  }

  async function stopSession(flatten = true) {
    setLoading(true)
    setError(null)
    try {
      const data = await apiFetch('/auto/session/stop', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ flatten }),
      })
      setStatus(data)
      await Promise.all([fetchPositions(), fetchRisk(), fetchJournal()])
    } catch (err) {
      setError(err.message)
    } finally {
      setLoading(false)
    }
  }

  async function toggleKillSwitch(enabled) {
    try {
      await apiFetch('/risk/kill-switch', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ enabled, reason: enabled ? 'Manual halt from UI' : '', cancel_open_orders: enabled }),
      })
      await fetchRisk()
      await fetchJournal()
    } catch (err) {
      setError(err.message)
    }
  }

  async function resolveAttention(entryOrderId, note = '') {
    setError(null)
    try {
      await apiFetch(`/auto/positions/${encodeURIComponent(entryOrderId)}/resolve`, {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ confirm: true, note }),
      })
      await Promise.all([fetchStatus(), fetchPositions(), fetchJournal()])
    } catch (err) {
      setError(err.message)
    }
  }

  function refresh() {
    fetchStatus()
    fetchPositions()
    fetchRisk()
    fetchJournal()
  }

  return {
    status, positions, risk, journal,
    loading, error, serverReady,
    startSession, stopSession, toggleKillSwitch, resolveAttention, refresh,
  }
}
