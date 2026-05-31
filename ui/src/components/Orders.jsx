import { useEffect, useMemo, useState } from 'react'

const DEFAULT_FORM = {
  symbol: '',
  side: 'buy',
  quantity: 1,
  price: '',
  duration: 'day',
}

const AUTO_REFRESH_MS = 5000
const CANCELABLE_STATUSES = new Set(['pending', 'open', 'partially_filled'])
const MODIFIABLE_STATUSES = new Set(['pending', 'open'])

function fmtMoney(value) {
  if (value == null || value === '') return '-'
  const n = Number(value)
  return Number.isFinite(n) ? `$${n.toFixed(2)}` : String(value)
}

function fmtDate(value) {
  if (!value) return '-'
  const parsed = new Date(value)
  return Number.isNaN(parsed.getTime()) ? String(value) : parsed.toLocaleString()
}

function fmtNumber(value, decimals = 2) {
  if (value == null || value === '') return '-'
  const n = Number(value)
  return Number.isFinite(n) ? n.toFixed(decimals) : String(value)
}

function apiErrorMessage(data, fallback) {
  if (typeof data?.detail === 'string') return data.detail
  if (data?.detail?.message) {
    const reasons = data.detail.risk?.reasons || []
    return reasons.length ? `${data.detail.message}: ${reasons.join('; ')}` : data.detail.message
  }
  return fallback
}

async function readJsonResponse(res) {
  const text = await res.text()
  try {
    return text ? JSON.parse(text) : {}
  } catch {
    throw new Error(`Expected JSON from API but received ${res.headers.get('content-type') || 'unknown content'}. Check the dev proxy/backend route.`)
  }
}

function orderId(order) {
  return order.id ?? order.order_id ?? order.partner_id ?? `${order.symbol}-${order.create_date ?? ''}`
}

function StatusPill({ status }) {
  const normalized = String(status || 'unknown').toLowerCase()
  const tone = normalized.includes('reject') || normalized.includes('cancel')
    ? 'bad'
    : normalized.includes('fill') || normalized === 'ok'
      ? 'good'
      : 'neutral'
  return <span className={`order-status order-status--${tone}`}>{status || 'unknown'}</span>
}

function orderStatus(order) {
  return String(order.status || '').toLowerCase()
}

function canCancelOrder(order) {
  return CANCELABLE_STATUSES.has(orderStatus(order))
}

function canModifyOrder(order) {
  return MODIFIABLE_STATUSES.has(orderStatus(order))
}

export default function Orders() {
  const [form, setForm] = useState(DEFAULT_FORM)
  const [orders, setOrders] = useState([])
  const [loading, setLoading] = useState(false)
  const [submitting, setSubmitting] = useState(false)
  const [refreshing, setRefreshing] = useState(false)
  const [error, setError] = useState(null)
  const [message, setMessage] = useState(null)
  const [lastResponse, setLastResponse] = useState(null)
  const [previewPayload, setPreviewPayload] = useState(null)
  const [autoRefresh, setAutoRefresh] = useState(true)
  const [lastRefresh, setLastRefresh] = useState(null)
  const [actionLoading, setActionLoading] = useState(null)
  const [modifyDraft, setModifyDraft] = useState(null)
  const [riskStatus, setRiskStatus] = useState(null)
  const [riskLoading, setRiskLoading] = useState(false)
  const [killReason, setKillReason] = useState('')

  const currentPayload = useMemo(() => ({
    symbol: form.symbol.trim(),
    side: form.side,
    quantity: Number(form.quantity),
    price: String(form.price),
    duration: form.duration,
  }), [form])

  const formIsValid = useMemo(() => {
    const qty = Number(form.quantity)
    const price = Number(form.price)
    return form.symbol.trim() && qty >= 1 && qty <= 10 && price > 0 && price <= 50
  }, [form])

  const previewMatchesForm = useMemo(() => (
    Boolean(previewPayload) && JSON.stringify(previewPayload) === JSON.stringify(currentPayload)
  ), [currentPayload, previewPayload])

  function updateField(field, value) {
    setForm(prev => ({ ...prev, [field]: value }))
    setMessage(null)
  }

  async function fetchOrders({ silent = false } = {}) {
    setRefreshing(true)
    if (!silent) setError(null)
    try {
      const res = await fetch('/orders/equity')
      const data = await readJsonResponse(res)
      if (!res.ok) throw new Error(apiErrorMessage(data, `HTTP ${res.status}`))
      setOrders(Array.isArray(data.orders) ? data.orders : [])
      setLastRefresh(new Date())
    } catch (err) {
      if (!silent) setError(err.message)
    } finally {
      setRefreshing(false)
    }
  }

  async function fetchRiskStatus({ silent = false } = {}) {
    setRiskLoading(true)
    if (!silent) setError(null)
    try {
      const res = await fetch('/risk/status')
      const data = await readJsonResponse(res)
      if (!res.ok) throw new Error(apiErrorMessage(data, `HTTP ${res.status}`))
      setRiskStatus(data)
    } catch (err) {
      if (!silent) setError(err.message)
    } finally {
      setRiskLoading(false)
    }
  }

  async function refreshDashboard({ silent = false } = {}) {
    await Promise.all([
      fetchOrders({ silent }),
      fetchRiskStatus({ silent }),
    ])
  }

  async function sendOrder(payload, preview) {
    const res = await fetch('/orders/equity', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ ...payload, preview }),
    })
    const data = await readJsonResponse(res)
    if (!res.ok) throw new Error(apiErrorMessage(data, `HTTP ${res.status}`))
    return data
  }

  async function previewOrder(event) {
    event.preventDefault()
    setLoading(true)
    setError(null)
    setMessage(null)
    setLastResponse(null)
    setPreviewPayload(null)

    try {
      const data = await sendOrder(currentPayload, true)
      setLastResponse(data.tradier?.order || data.tradier || data)
      setPreviewPayload(currentPayload)
      setMessage('Preview returned from Tradier. Review it, then submit this exact order.')
    } catch (err) {
      setError(err.message)
    } finally {
      setLoading(false)
    }
  }

  async function placePreviewedOrder() {
    if (!previewMatchesForm) return
    setSubmitting(true)
    setError(null)
    setMessage(null)

    try {
      const data = await sendOrder(currentPayload, false)
      setLastResponse(data.tradier?.order || data.tradier || data)
      setMessage('Order submitted to Tradier.')
      setPreviewPayload(null)
      await refreshDashboard()
    } catch (err) {
      setError(err.message)
    } finally {
      setSubmitting(false)
    }
  }

  async function cancelOrder(order) {
    if (!canCancelOrder(order)) return
    const id = order.id ?? order.order_id
    if (!id) return
    if (!window.confirm(`Cancel order ${id}?`)) return

    setActionLoading(`cancel-${id}`)
    setError(null)
    setMessage(null)
    try {
      const res = await fetch(`/orders/equity/${encodeURIComponent(id)}`, { method: 'DELETE' })
      const data = await readJsonResponse(res)
      if (!res.ok) throw new Error(apiErrorMessage(data, `HTTP ${res.status}`))
      setLastResponse(data.tradier || data)
      setMessage(`Cancel request sent for order ${id}.`)
      await refreshDashboard()
    } catch (err) {
      setError(err.message)
    } finally {
      setActionLoading(null)
    }
  }

  function startModify(order) {
    const id = order.id ?? order.order_id
    if (!id || !canModifyOrder(order)) return
    setError(null)
    setMessage(null)
    setModifyDraft({
      id,
      symbol: order.symbol || '',
      price: order.price ? String(order.price) : '',
      duration: order.duration || 'day',
    })
  }

  async function submitModify(event) {
    event.preventDefault()
    if (!modifyDraft) return

    setActionLoading(`modify-${modifyDraft.id}`)
    setError(null)
    setMessage(null)
    try {
      const res = await fetch(`/orders/equity/${encodeURIComponent(modifyDraft.id)}`, {
        method: 'PUT',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({
          type: 'limit',
          duration: modifyDraft.duration,
          price: String(modifyDraft.price),
        }),
      })
      const data = await readJsonResponse(res)
      if (!res.ok) throw new Error(apiErrorMessage(data, `HTTP ${res.status}`))
      setLastResponse(data.tradier || data)
      setMessage(`Modify request sent for order ${modifyDraft.id}.`)
      setModifyDraft(null)
      await refreshDashboard()
    } catch (err) {
      setError(err.message)
    } finally {
      setActionLoading(null)
    }
  }

  async function setKillSwitch(enabled, cancelOpenOrders = false) {
    setActionLoading('kill-switch')
    setError(null)
    setMessage(null)
    try {
      const res = await fetch('/risk/kill-switch', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({
          enabled,
          reason: enabled ? (killReason || 'Manual halt') : 'Manual resume',
          cancel_open_orders: cancelOpenOrders,
        }),
      })
      const data = await readJsonResponse(res)
      if (!res.ok) throw new Error(apiErrorMessage(data, `HTTP ${res.status}`))
      setMessage(enabled ? 'Kill switch enabled.' : 'Kill switch disabled.')
      if (!enabled) setKillReason('')
      await refreshDashboard()
    } catch (err) {
      setError(err.message)
    } finally {
      setActionLoading(null)
    }
  }

  useEffect(() => {
    refreshDashboard()
  }, [])

  useEffect(() => {
    if (!autoRefresh) return undefined
    const timer = window.setInterval(() => {
      refreshDashboard({ silent: true })
    }, AUTO_REFRESH_MS)
    return () => window.clearInterval(timer)
  }, [autoRefresh])

  return (
    <div className="orders-page">
      <div className="port-header">
        <div>
          <h2 className="port-title">Orders</h2>
          <span className="port-subtitle">Tradier equity limit orders · max 10 shares · max $50 limit price</span>
        </div>
        <button className="port-clear-btn" onClick={() => refreshDashboard()} disabled={refreshing || riskLoading}>
          {refreshing ? 'Refreshing...' : 'Refresh'}
        </button>
      </div>

      <div className={`risk-panel ${riskStatus?.kill_switch?.enabled ? 'risk-panel--halted' : ''}`}>
        <div className="risk-panel-head">
          <div>
            <h3 className="port-section-title">Risk Controls</h3>
            <span className="port-subtitle">
              {riskLoading ? 'Refreshing risk state...' : `Updated ${riskStatus?.timestamp ? fmtDate(riskStatus.timestamp) : '-'}`}
            </span>
          </div>
          <StatusPill status={riskStatus?.kill_switch?.enabled ? 'halted' : 'active'} />
        </div>

        <div className="risk-grid">
          <div className="risk-cell">
            <span>Daily P&L</span>
            <strong style={{ color: (riskStatus?.daily_pnl || 0) < 0 ? 'var(--red)' : 'var(--green)' }}>
              {fmtMoney(riskStatus?.daily_pnl)}
            </strong>
          </div>
          <div className="risk-cell">
            <span>Loss Room</span>
            <strong>{fmtMoney(riskStatus?.daily_loss_remaining)}</strong>
          </div>
          <div className="risk-cell">
            <span>Open Orders</span>
            <strong>{riskStatus?.open_orders ?? '-'}/{riskStatus?.config?.max_concurrent_trades ?? '-'}</strong>
          </div>
          <div className="risk-cell">
            <span>Trades Today</span>
            <strong>{riskStatus?.trades_today ?? '-'}/{riskStatus?.config?.max_trades_per_day ?? '-'}</strong>
          </div>
          <div className="risk-cell">
            <span>Max Spread</span>
            <strong>${fmtNumber(riskStatus?.config?.max_spread, 3)}</strong>
          </div>
          <div className="risk-cell">
            <span>Max Position</span>
            <strong>{riskStatus?.config?.max_position_size ?? '-'}</strong>
          </div>
        </div>

        {riskStatus?.kill_switch?.enabled && (
          <div className="risk-halt-reason">
            {riskStatus.kill_switch.reason || 'Manual halt is active.'}
          </div>
        )}

        <div className="risk-actions">
          <input
            type="text"
            className="risk-reason-input"
            value={killReason}
            onChange={e => setKillReason(e.target.value)}
            placeholder="Kill switch reason"
          />
          <button
            type="button"
            className="order-action-btn order-action-btn--danger"
            disabled={actionLoading === 'kill-switch' || riskStatus?.kill_switch?.enabled}
            onClick={() => setKillSwitch(true, false)}
          >
            Halt New Orders
          </button>
          <button
            type="button"
            className="order-action-btn order-action-btn--danger"
            disabled={actionLoading === 'kill-switch' || riskStatus?.kill_switch?.enabled}
            onClick={() => setKillSwitch(true, true)}
          >
            Halt + Cancel Open
          </button>
          <button
            type="button"
            className="order-action-btn"
            disabled={actionLoading === 'kill-switch' || !riskStatus?.kill_switch?.enabled}
            onClick={() => setKillSwitch(false, false)}
          >
            Resume
          </button>
        </div>

        {riskStatus?.recent_events?.length > 0 && (
          <div className="risk-journal">
            {riskStatus.recent_events.slice(0, 5).map(event => (
              <div className="risk-journal-row" key={event.id}>
                <span>{event.event_type}</span>
                <strong>{event.status}</strong>
                <em>{event.symbol || '-'}</em>
                <small>{fmtDate(event.created_at)}</small>
              </div>
            ))}
          </div>
        )}
      </div>

      <div className="order-refresh-row">
        <label className="order-auto-toggle">
          <input
            type="checkbox"
            checked={autoRefresh}
            onChange={e => setAutoRefresh(e.target.checked)}
          />
          Auto refresh
        </label>
        <span>
          Every {AUTO_REFRESH_MS / 1000}s · Last refresh: {lastRefresh ? lastRefresh.toLocaleTimeString() : '-'}
        </span>
      </div>

      <form className="order-ticket" onSubmit={previewOrder}>
        <div className="order-ticket-grid">
          <div className="form-group">
            <label>Symbol</label>
            <input
              type="text"
              className="ticker-input"
              value={form.symbol}
              onChange={e => updateField('symbol', e.target.value.toUpperCase())}
              placeholder="AAPL"
              maxLength={12}
            />
          </div>
          <div className="form-group">
            <label>Side</label>
            <select value={form.side} onChange={e => updateField('side', e.target.value)}>
              <option value="buy">Buy</option>
              <option value="sell">Sell</option>
              <option value="sell_short">Sell Short</option>
              <option value="buy_to_cover">Buy to Cover</option>
            </select>
          </div>
          <div className="form-group">
            <label>Qty</label>
            <input
              type="number"
              min="1"
              max="10"
              value={form.quantity}
              onChange={e => updateField('quantity', e.target.value)}
            />
          </div>
          <div className="form-group">
            <label>Limit Price</label>
            <input
              type="number"
              min="0.01"
              max="50"
              step="0.01"
              value={form.price}
              onChange={e => updateField('price', e.target.value)}
              placeholder="50.00"
            />
          </div>
          <div className="form-group">
            <label>Duration</label>
            <select value={form.duration} onChange={e => updateField('duration', e.target.value)}>
              <option value="day">Day</option>
              <option value="gtc">GTC</option>
              <option value="pre">Pre</option>
              <option value="post">Post</option>
            </select>
          </div>
          <div className="order-ticket-actions">
            <button className="scan-btn" type="submit" disabled={!formIsValid || loading || submitting}>
              {loading ? 'Previewing...' : previewMatchesForm ? 'Preview Again' : 'Preview Order'}
            </button>
            <button
              className="order-submit-btn"
              type="button"
              disabled={!previewMatchesForm || submitting || loading}
              onClick={placePreviewedOrder}
              title={previewMatchesForm ? 'Submit the previewed order' : 'Preview the current order before submitting'}
            >
              {submitting ? 'Submitting...' : 'Submit Order'}
            </button>
          </div>
        </div>
      </form>

      {error && <div className="error-banner">Error: {error}</div>}
      {message && <div className="order-message">{message}</div>}

      {lastResponse && (
        <div className="order-response">
          <h3 className="port-section-title">Last Tradier Response</h3>
          <pre>{JSON.stringify(lastResponse, null, 2)}</pre>
        </div>
      )}

      {modifyDraft && (
        <form className="order-modify-form" onSubmit={submitModify}>
          <div>
            <h3 className="port-section-title">Modify Order {modifyDraft.id}</h3>
            <span className="port-subtitle">{modifyDraft.symbol || 'Working order'} · limit orders only · max $50 price</span>
          </div>
          <div className="form-group">
            <label>New Limit Price</label>
            <input
              type="number"
              min="0.01"
              max="50"
              step="0.01"
              value={modifyDraft.price}
              onChange={e => setModifyDraft(prev => ({ ...prev, price: e.target.value }))}
            />
          </div>
          <div className="form-group">
            <label>Duration</label>
            <select
              value={modifyDraft.duration}
              onChange={e => setModifyDraft(prev => ({ ...prev, duration: e.target.value }))}
            >
              <option value="day">Day</option>
              <option value="gtc">GTC</option>
              <option value="pre">Pre</option>
              <option value="post">Post</option>
            </select>
          </div>
          <div className="order-ticket-actions">
            <button
              className="order-submit-btn"
              type="submit"
              disabled={actionLoading === `modify-${modifyDraft.id}` || Number(modifyDraft.price) <= 0 || Number(modifyDraft.price) > 50}
            >
              {actionLoading === `modify-${modifyDraft.id}` ? 'Saving...' : 'Save Change'}
            </button>
            <button className="port-clear-btn" type="button" onClick={() => setModifyDraft(null)}>
              Cancel Edit
            </button>
          </div>
        </form>
      )}

      <div className="port-section">
        <div className="port-table-header">
          <h3 className="port-section-title">Today&apos;s Account Orders</h3>
          <span className="port-subtitle">{orders.length} orders</span>
        </div>
        <div className="port-table-wrap">
          <table className="port-table orders-table">
            <thead>
              <tr>
                <th className="port-th">ID</th>
                <th className="port-th">Symbol</th>
                <th className="port-th">Side</th>
                <th className="port-th port-th--num">Qty</th>
                <th className="port-th port-th--num">Price</th>
                <th className="port-th">Type</th>
                <th className="port-th">Status</th>
                <th className="port-th">Created</th>
                <th className="port-th">Actions</th>
              </tr>
            </thead>
            <tbody>
              {orders.length === 0 ? (
                <tr>
                  <td className="port-td orders-empty-row" colSpan="9">
                    No Tradier orders returned for today.
                  </td>
                </tr>
              ) : (
                orders.map(order => (
                  <tr className="port-row" key={orderId(order)}>
                    <td className="port-td port-td--symbol">{order.id ?? order.order_id ?? '-'}</td>
                    <td className="port-td port-td--symbol">{order.symbol ?? '-'}</td>
                    <td className="port-td">{order.side ?? '-'}</td>
                    <td className="port-td port-td--num">{order.quantity ?? '-'}</td>
                    <td className="port-td port-td--num">{fmtMoney(order.price)}</td>
                    <td className="port-td">{order.type ?? '-'}</td>
                    <td className="port-td"><StatusPill status={order.status} /></td>
                    <td className="port-td">{fmtDate(order.create_date ?? order.transaction_date ?? order.date)}</td>
                    <td className="port-td">
                      <div className="order-row-actions">
                        <button
                          type="button"
                          className="order-action-btn"
                          disabled={!canModifyOrder(order)}
                          onClick={() => startModify(order)}
                        >
                          Modify
                        </button>
                        <button
                          type="button"
                          className="order-action-btn order-action-btn--danger"
                          disabled={!canCancelOrder(order) || actionLoading === `cancel-${order.id ?? order.order_id}`}
                          onClick={() => cancelOrder(order)}
                        >
                          {actionLoading === `cancel-${order.id ?? order.order_id}` ? 'Canceling...' : 'Cancel'}
                        </button>
                      </div>
                    </td>
                  </tr>
                ))
              )}
            </tbody>
          </table>
        </div>
      </div>
    </div>
  )
}
