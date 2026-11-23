import { Badge, Banner, Card, Dot, Empty, Loading, PageHeader, Stat, num, pct, rMultiple, signedUsd, trend, usd } from '../ui/kit'

// Home page: the three paper accounts side by side, the market, recent trades, what runs next.
// Data: GET /overview (api/overview.py), loaded by App so the side menu's status dots share it.

const REASONS = { stop: 'Stop', target: 'Target', eod_flat: 'End of day', week_end: 'Week end' }

function when(iso) {
  if (!iso) return '–'
  const d = new Date(iso)
  return d.toLocaleString(undefined, { weekday: 'short', hour: 'numeric', minute: '2-digit' })
}

function AccountCard({ name, style, onOpen, value, change, changeTone, stats, foot, error }) {
  return (
    <button type="button" className="k-card" onClick={onOpen} aria-label={`Open ${name}`}>
      <div className="k-card-head">
        <h2>{name}</h2>
        <Badge>{style}</Badge>
      </div>
      {error ? <span className="k-down">{error}</span> : (
        <>
          <div className="k-stat k-stat--lg">
            <span className="k-stat-value">{value}</span>
            <span className={`k-stat-sub ${changeTone ? `k-${changeTone}` : ''}`} style={{ fontWeight: 500 }}>{change}</span>
          </div>
          <div className="k-grid k-grid--3" style={{ gap: 8 }}>
            {stats.map(s => <Stat key={s.label} size="sm" {...s} />)}
          </div>
        </>
      )}
      <div className="k-card-aside" style={{ borderTop: '1px solid var(--border)', paddingTop: 12 }}>{foot}</div>
    </button>
  )
}

export default function Overview({ data, error, onNavigate }) {
  if (error && !data) return <Banner kind="bad" title="Could not load the overview.">{error}</Banner>
  if (!data) return <Loading label="Loading overview…" />

  const m = data.market || {}
  const a = data.accounts || {}
  const ap = a.autopilot || {}
  const tr = a.trade_research || {}
  const wk = a.weekly || {}
  const latest = wk.latest
  const today = new Date(data.session?.now_et || data.generated_at)
  const dateLabel = today.toLocaleDateString(undefined, { weekday: 'long', month: 'short', day: 'numeric' })

  return (
    <>
      <PageHeader
        title="Overview"
        subtitle={`${dateLabel} · ${data.session?.label || ''} · all accounts are paper money`}
        actions={!m.error && (
          <>
            <span className="k-chip">
              <span className="k-chip-label">SPY</span><strong>{num(m.spy?.close) ? m.spy.close.toFixed(2) : '–'}</strong>
              <span className={`k-${trend(m.spy?.ret_1w)}`} style={{ fontSize: 13 }}>{pct(m.spy?.ret_1w)} wk</span>
            </span>
            <span className="k-chip">
              <span className="k-chip-label">VIX</span><strong>{num(m.vix) ? m.vix.toFixed(2) : '–'}</strong>
              <span className={m.stand_down ? 'k-warn' : 'k-muted'} style={{ fontSize: 13 }}>{m.stand_down ? 'stand-down' : 'normal'}</span>
            </span>
          </>
        )}
      />

      {m.stand_down && (
        <Banner kind="warn" title={`VIX is ${m.vix.toFixed(2)}, above ${m.stand_down_at}.`}>
          Weekly Picks makes no new picks and AutoPilot stands down until volatility eases.
        </Banner>
      )}

      {a.error ? <Banner kind="bad" title="Accounts unavailable.">{a.error}</Banner> : (
        <section aria-label="Paper accounts" className="k-grid k-grid--3">
          <AccountCard
            name="AutoPilot" style="Day trading" onOpen={() => onNavigate('autopilot')} error={ap.error}
            value={usd(ap.value)} change={`${signedUsd(ap.pnl)} · ${pct(ap.return_pct)}`} changeTone={trend(ap.pnl)}
            stats={[{ label: 'Trades', value: ap.trades ?? '–' },
                    { label: 'Win rate', value: num(ap.win_rate) ? `${Math.round(ap.win_rate * 100)}%` : '–' },
                    { label: 'Per trade', value: rMultiple(ap.avg_r), tone: trend(ap.avg_r) }]}
            foot={ap.verdict_detail || 'Starts automatically on trading days'}
          />
          <AccountCard
            name="Trade Research" style="Buy and hold" onOpen={() => onNavigate('research')} error={tr.error}
            value={tr.started ? usd(tr.value) : usd(25000)}
            change={tr.started ? `${signedUsd(tr.pnl)} · ${pct(tr.return_pct)}` : 'Not started yet'} changeTone={trend(tr.pnl)}
            stats={[{ label: 'Holdings', value: tr.open_positions ?? '–' },
                    { label: 'SPY same days', value: pct(tr.spy_return_pct) },
                    { label: 'vs SPY', value: num(tr.vs_spy_pts) ? `${tr.vs_spy_pts > 0 ? '+' : ''}${tr.vs_spy_pts.toFixed(2)} pts` : '–', tone: trend(tr.vs_spy_pts) }]}
            foot="Daily paper run on trading days, 10:00 ET"
          />
          <AccountCard
            name="Weekly Picks" style="Swing, local AI" onOpen={() => onNavigate('weekly')}
            value={num(wk.value) ? usd(wk.value) : '–'}
            change={wk.closed ? `${signedUsd(wk.pnl)} · ${pct(wk.return_pct)}` : (wk.open || wk.pending) ? `${wk.open} open · ${wk.pending} waiting to fill` : 'No trades yet'}
            changeTone={wk.closed ? trend(wk.pnl) : ''}
            stats={[{ label: 'This week', value: !latest ? '–' : latest.stand_down ? 'No picks' : `${latest.picks} picks`, tone: latest?.stand_down ? 'warn' : '' },
                    { label: 'Closed trades', value: wk.closed ?? 0 },
                    { label: 'Per trade', value: rMultiple(wk.avg_r), tone: trend(wk.avg_r) }]}
            foot={latest ? `Last research: week of ${latest.week_of}, ${latest.model}` : 'Waiting for the first research run'}
          />
        </section>
      )}

      <div className="k-row">
        <Card className="k-main" title="Recent trades"
              aside={<button type="button" className="k-link" onClick={() => onNavigate('performance')}>Accounts over time</button>}>
          {Array.isArray(data.recent_trades) && data.recent_trades.length ? (
            <div className="k-table-wrap">
              <table className="k-table">
                <thead><tr><th>When</th><th>Account</th><th>Stock</th><th>Exit</th><th className="k-num">P&amp;L</th></tr></thead>
                <tbody>
                  {data.recent_trades.map((t, i) => (
                    <tr key={i}>
                      <td className="k-muted">{when(t.at)}</td>
                      <td>{t.account}</td>
                      <td><strong>{t.symbol}</strong></td>
                      <td>{REASONS[t.reason] || t.reason}{t.detail ? <span className="k-muted"> · {t.detail}</span> : null}</td>
                      <td className={`k-num k-${trend(t.pnl)}`}>{t.pnl == null ? '–' : signedUsd(t.pnl)}</td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>
          ) : <Empty title="No closed trades yet" />}
        </Card>

        <div className="k-aside" style={{ display: 'flex', flexDirection: 'column', gap: 16 }}>
          <Card title="Coming up">
            {Array.isArray(data.schedule) ? (
              <ul className="k-list">
                {data.schedule.map((s, i) => <li key={i}><span className="k-list-when">{s.when}</span><span>{s.what}</span></li>)}
              </ul>
            ) : <span className="k-muted">Schedule unavailable</span>}
          </Card>
          <Card title="System">
            <div className="k-kv"><span>Weekly research received</span>
              <span>{data.system?.last_research ? `week of ${data.system.last_research.week_of}` : 'none yet'}</span></div>
            <div className="k-kv"><span>Email updates</span>
              <span><Dot kind={data.system?.email ? 'good' : 'warn'} /> {data.system?.email ? 'On' : 'Off'}</span></div>
            <div className="k-kv"><span>Claude comparison</span>
              <span><Dot kind={data.system?.claude_compare ? 'good' : 'neutral'} /> {data.system?.claude_compare ? 'On' : 'Off'}</span></div>
            {a.ai_cost && !a.ai_cost.error && (
              <div className="k-kv"><span>Claude spend so far</span><span>{usd(a.ai_cost.total_usd)}</span></div>
            )}
            {data.live_orders_possible && (
              <div className="k-card-aside" style={{ borderTop: '1px solid var(--border)', paddingTop: 10 }}>
                <Badge kind="live">LIVE</Badge> Only the Orders page can send real orders, and only when you submit one.
              </div>
            )}
          </Card>
        </div>
      </div>
    </>
  )
}
