import { useState, useEffect, useCallback } from 'react'

export function useAuth() {
  const [user, setUser]       = useState(undefined)  // undefined = loading
  const [error, setError]     = useState(null)

  useEffect(() => {
    fetch('/auth/me', { credentials: 'include' })
      .then(r => r.ok ? r.json() : null)
      .then(data => setUser(data?.username ?? null))
      .catch(() => setUser(null))
  }, [])

  const login = useCallback(async (username, password) => {
    setError(null)
    const res = await fetch('/auth/login', {
      method: 'POST',
      credentials: 'include',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ username, password }),
    })
    const data = await res.json()
    if (!res.ok) {
      setError(data.detail || 'Login failed')
      return false
    }
    setUser(data.username)
    return true
  }, [])

  const logout = useCallback(async () => {
    await fetch('/auth/logout', { method: 'POST', credentials: 'include' })
    setUser(null)
  }, [])

  return { user, loading: user === undefined, error, login, logout }
}
