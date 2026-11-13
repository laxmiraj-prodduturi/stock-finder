import { useEffect, useState } from 'react'

// Badge for the Top 50 tab: how many entered/exited alerts arrived since the
// list was last opened. "Seen" is remembered per browser.
const KEY = 'top50-seen-run'
const EVENT = 'top50-seen'

function seenRun() {
  try { return Number(localStorage.getItem(KEY) || 0) } catch { return 0 }
}

export function markTop50Seen(runId) {
  try { localStorage.setItem(KEY, String(runId)) } catch { /* ignore */ }
  window.dispatchEvent(new Event(EVENT))
}

export function useTop50Alerts(user) {
  const [count, setCount] = useState(0)

  useEffect(() => {
    if (!user) return
    let stop = false
    async function check() {
      try {
        const res = await fetch('/top50/changes?limit=200')
        if (!res.ok) return
        const { changes = [] } = await res.json()
        const seen = seenRun()
        if (!stop) setCount(changes.filter(c => c.run_id > seen).length)
      } catch { /* ignore */ }
    }
    check()
    const t = setInterval(check, 10 * 60 * 1000)
    const onSeen = () => setCount(0)
    window.addEventListener(EVENT, onSeen)
    return () => { stop = true; clearInterval(t); window.removeEventListener(EVENT, onSeen) }
  }, [user])

  return count
}
