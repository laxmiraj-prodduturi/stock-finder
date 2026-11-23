import { useCallback, useEffect, useMemo, useState } from 'react'
import { Badge, Banner, Card, Dot, Empty, Loading, PageHeader, SectionTabs, Stat, num, pct } from '../ui/kit'

// Always-on research from the research Mac: one row per stock with its latest note.
// Data: GET /radar/overview and /radar/notes/{symbol} (api/radar/router.py).

const SEG_LABEL = { holding: 'Holding', day_pick: 'Day pick', top50: 'Top 50' }
const FLAG_LABEL = {
  avoid_today: 'Avoid today', thesis_risk: 'Thesis risk', breakout: 'Breakout', breakdown: 'Breakdown',
  news_catalyst: 'News', overextended: 'Overextended',
}
const FLAG_KIND = { avoid_today: 'bad', thesis_risk: 'bad', breakdown: 'bad', breakout: 'good', news_catalyst: 'info', overextended: 'warn' }
const STANCE_KIND = { bullish: 'good', bearish: 'bad', neutral: 'neutral' }
const EVENT_LABEL = {
  sma50_cross_up: '↑ 50-day', sma50_cross_down: '↓ 50-day', macd_cross_up: 'MACD ↑', macd_cross_down: 'MACD ↓',
  new_20d_high: '20-day high', new_20d_low: '20-day low', breakout_20d: 'Breakout', gap_up_3pct: 'Gap up',
  gap_down_3pct: 'Gap down', orb_break_up: 'ORB ↑', orb_break_down: 'ORB ↓', rvol_2x: 'Volume 2×',
  big_move_up: 'Big move ↑', big_move_down: 'Big move ↓', rsi_overbought: 'RSI > 70', rsi_oversold: 'RSI < 30',
  near_support: 'At support', near_resistance: 'At resistance',
}

function ago(iso) {
  if (!iso) return '–'
  const m = Math.round((Date.now() - new Date(iso).getTime()) / 60000)
  if (m < 60) return `${Math.max(m, 0)} min ago`
  if (m < 48 * 60) return `${Math.round(m / 60)} h ago`
  return `${Math.round(m / 1440)} d ago`
}

function sentimentTone(v) {
  if (!num(v)) return ''
  return v >= 0.25 ? 'up' : v <= -0.25 ? 'down' : ''
}

function NoteDetail({ symbol }) {
  const [data, setData] = useState(null)
  useEffect(() => {
    let live = true
    fetch(`/radar/notes/${symbol}`).then(r => r.json()).then(d => live && setData(d)).catch(() => {})
    return () => { live = false }
  }, [symbol])
  if (!data) return <Loading label="Loading notes…" />
  const n = data.notes[0]
  if (!n) return <Empty title="No notes yet" />
  const lv = n.technical?.levels || {}
  return (
    <div className="k-row" style={{ padding: '6px 0 4px' }}>
      <div className="k-main" style={{ display: 'flex', flexDirection: 'column', gap: 10 }}>
        <div>{n.summary}</div>
        {n.technical_read && <div><strong>Technicals. </strong><span className="k-muted">{n.technical_read}</span></div>}
        {n.sentiment_read && <div><strong>News. </strong><span className="k-muted">{n.sentiment_read}</span></div>}
        {!!n.risks?.length && <div><strong>Risks. </strong><span className="k-muted">{n.risks.join(' · ')}</span></div>}
        {n.watch_for && <div><strong>Watch for. </strong><span className="k-muted">{n.watch_for}</span></div>}
        <div className="k-muted" style={{ fontSize: 12 }}>
          Why reviewed: {(n.reasons || []).join('; ')} · {n.model}{num(n.seconds) ? ` · ${Math.round(n.seconds)} s` : ''}
        </div>
      </div>
      <div className="k-aside" style={{ display: 'flex', flexDirection: 'column', gap: 8 }}>
        <div className="k-kv"><span>Support</span><span>{(lv.support || []).join(', ') || '–'}</span></div>
        <div className="k-kv"><span>Resistance</span><span>{(lv.resistance || []).join(', ') || '–'}</span></div>
        <div className="k-kv"><span>RSI (14)</span><span>{n.technical?.rsi14 ?? '–'}</span></div>
        <div className="k-kv"><span>1 week</span><span>{pct(n.technical?.ret_1w)}</span></div>
        {!!data.headlines.length && (
          <details>
            <summary className="k-link" style={{ cursor: 'pointer' }}>{data.headlines.length} headlines with scores</summary>
            {data.headlines.map((h, i) => (
              <div key={i} style={{ fontSize: 13, marginTop: 6 }}>
                <span className={`k-${sentimentTone(h.score)}`} style={{ fontVariantNumeric: 'tabular-nums' }}>
                  {num(h.score) ? `${h.score > 0 ? '+' : ''}${h.score.toFixed(2)}` : '–'}
                </span>{' '}
                {h.url ? <a href={h.url} target="_blank" rel="noreferrer">{h.title}</a> : h.title}
              </div>
            ))}
          </details>
        )}
        {data.notes.length > 1 && (
          <div className="k-muted" style={{ fontSize: 12 }}>
            Earlier: {data.notes.slice(1, 5).map(x => `${x.stance} (${ago(x.created_at)})`).join(' · ')}
          </div>
        )}
      </div>
    </div>
  )
}

export default function ResearchRadar() {
  const [data, setData] = useState(null)
  const [err, setErr] = useState(null)
  const [tab, setTab] = useState('all')
  const [open, setOpen] = useState(null)

  const load = useCallback(async () => {
    try {
      const res = await fetch('/radar/overview')
      if (!res.ok) throw new Error(`HTTP ${res.status}`)
      setData(await res.json()); setErr(null)
    } catch (e) { setErr(String(e.message || e)) }
  }, [])
  useEffect(() => { load(); const t = setInterval(load, 60_000); return () => clearInterval(t) }, [load])

  const notes = useMemo(() => data?.notes || [], [data])
  const counts = useMemo(() => ({
    all: notes.length,
    holding: notes.filter(n => n.segments?.includes('holding')).length,
    day_pick: notes.filter(n => n.segments?.includes('day_pick')).length,
    top50: notes.filter(n => n.segments?.includes('top50')).length,
    flagged: notes.filter(n => n.flags?.length).length,
  }), [notes])
  const shown = tab === 'all' ? notes : tab === 'flagged' ? notes.filter(n => n.flags?.length)
    : notes.filter(n => n.segments?.includes(tab))

  if (err && !data) return <Banner kind="bad" title="Could not load the research radar.">{err}</Banner>
  if (!data) return <Loading label="Loading research radar…" />
  const tick = data.last_tick
  const bull = notes.filter(n => n.stance === 'bullish').length
  const bear = notes.filter(n => n.stance === 'bearish').length

  return (
    <>
      <PageHeader
        crumb="Research / Research radar"
        title="Research radar"
        subtitle="Technical analysis and news sentiment from open-source models on the research Mac, around the clock"
        status={tick ? <Badge kind="good"><Dot kind="good" /> Last check {ago(tick.at)}</Badge> : <Badge>Waiting for the research Mac</Badge>}
      />

      <section className="k-grid k-grid--4" aria-label="Summary">
        <div className="k-tile"><Stat label="Stocks with notes" value={notes.length} sub={tick ? `${tick.symbols} watched` : null} /></div>
        <div className="k-tile"><Stat label="Bullish / bearish" value={`${bull} / ${bear}`} sub={`${notes.length - bull - bear} neutral`} /></div>
        <div className="k-tile"><Stat label="Flagged" value={counts.flagged} tone={counts.flagged ? 'warn' : ''} sub="avoid today, thesis risk, breakouts…" /></div>
        <div className="k-tile"><Stat label="Headline sentiment" value={tick?.sentiment_engine === 'llm' ? 'Local LLM' : 'FinBERT'}
                                      sub={tick ? `${tick.headlines} new headlines last check` : 'scores −1 to +1'} /></div>
      </section>

      <Card>
        <SectionTabs label="Filter by list" active={tab} onChange={setTab} tabs={[
          { id: 'all', label: 'All', count: counts.all }, { id: 'flagged', label: 'Flagged', count: counts.flagged },
          { id: 'holding', label: 'Holdings', count: counts.holding }, { id: 'day_pick', label: 'Day picks', count: counts.day_pick },
          { id: 'top50', label: 'Top 50', count: counts.top50 }]} />
        {shown.length ? (
          <div className="k-table-wrap">
            <table className="k-table">
              <thead><tr><th>Stock</th><th>Lists</th><th>Stance</th><th>Flags</th><th>News</th><th>Technicals</th><th className="k-num">Updated</th></tr></thead>
              <tbody>
                {shown.map(n => (
                  <FragmentRow key={n.symbol} n={n} open={open === n.symbol} onToggle={() => setOpen(open === n.symbol ? null : n.symbol)} />
                ))}
              </tbody>
            </table>
          </div>
        ) : <Empty title="No notes here yet">The research Mac writes a note when something changes: news, a technical event, or a stale review.</Empty>}
      </Card>
      <div className="k-muted" style={{ fontSize: 12 }}>{data.disclaimer}</div>
    </>
  )
}

function FragmentRow({ n, open, onToggle }) {
  const sent = n.sentiment_detail
  return (
    <>
      <tr>
        <td>
          <button type="button" className="k-link" style={{ fontSize: 14, fontWeight: 700, color: 'var(--text-strong)' }}
                  aria-expanded={open} onClick={onToggle}>{open ? '▾' : '▸'} {n.symbol}</button>
          <div className="k-muted" style={{ fontSize: 12 }}>{num(n.price) ? `$${n.price.toFixed(2)}` : ''}{num(n.technical?.day_change_pct) ? ` · ${pct(n.technical.day_change_pct)}` : ''}</div>
        </td>
        <td>{(n.segments || []).map(s => <span key={s} style={{ marginRight: 4 }}><Badge>{SEG_LABEL[s] || s}</Badge></span>)}</td>
        <td><Badge kind={STANCE_KIND[n.stance]}>{n.stance}</Badge> <span className="k-muted">{n.confidence}/10</span></td>
        <td className="k-wrap">{(n.flags || []).map(f => <span key={f} style={{ marginRight: 4 }}><Badge kind={FLAG_KIND[f]}>{FLAG_LABEL[f] || f}</Badge></span>)}</td>
        <td>
          <span className={`k-${sentimentTone(n.sentiment)}`}>{num(n.sentiment) ? `${n.sentiment > 0 ? '+' : ''}${n.sentiment.toFixed(2)}` : '–'}</span>
          {sent && <span className="k-muted" style={{ fontSize: 12 }}> · {sent.n} headlines</span>}
        </td>
        <td className="k-wrap" style={{ maxWidth: 260 }}>
          <span className="k-muted" style={{ fontSize: 12 }}>
            {(n.technical?.events || []).filter(e => EVENT_LABEL[e]).map(e => EVENT_LABEL[e]).join(' · ') || '–'}
          </span>
        </td>
        <td className="k-num k-muted">{ago(n.created_at)}</td>
      </tr>
      {open && <tr><td colSpan={7} className="k-wrap"><NoteDetail symbol={n.symbol} /></td></tr>}
    </>
  )
}
