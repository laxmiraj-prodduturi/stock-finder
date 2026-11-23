// Shared building blocks for every page, so the tabs look and behave the same.
// Styles live in kit.css (class names prefixed "k-"); colours come from the tokens in App.css.

export const num = v => v != null && Number.isFinite(Number(v))

export const usd = (v, digits = 2) => !num(v) ? '–'
  : `${Number(v) < 0 ? '−' : ''}$${Math.abs(Number(v)).toLocaleString(undefined, { minimumFractionDigits: digits, maximumFractionDigits: digits })}`

export const signedUsd = v => !num(v) ? '–' : `${Number(v) > 0 ? '+' : ''}${usd(v)}`

export const pct = (v, digits = 2) => !num(v) ? '–'
  : `${Number(v) > 0 ? '+' : Number(v) < 0 ? '−' : ''}${Math.abs(Number(v)).toFixed(digits)}%`

export const rMultiple = v => !num(v) ? '–' : `${Number(v) > 0 ? '+' : Number(v) < 0 ? '−' : ''}${Math.abs(Number(v)).toFixed(2)}R`

/** 'up' | 'down' | '' for colouring a number by its sign */
export const trend = v => !num(v) || Number(v) === 0 ? '' : Number(v) > 0 ? 'up' : 'down'

export function PageHeader({ title, subtitle, crumb, status, actions, children }) {
  return (
    <div className="k-page-head">
      {crumb && <div className="k-crumb">{crumb}</div>}
      <div className="k-page-row">
        <div className="k-page-title">
          <div className="k-title-line">
            <h1>{title}</h1>
            {status}
          </div>
          {subtitle && <p className="k-sub">{subtitle}</p>}
        </div>
        {actions && <div className="k-actions">{actions}</div>}
      </div>
      {children}
    </div>
  )
}

export function Card({ title, aside, children, className = '', as: Tag = 'section', ...rest }) {
  return (
    <Tag className={`k-card ${className}`} {...rest}>
      {(title || aside) && (
        <div className="k-card-head">
          {title && <h2>{title}</h2>}
          {aside && <div className="k-card-aside">{aside}</div>}
        </div>
      )}
      {children}
    </Tag>
  )
}

export function Stat({ label, value, sub, tone = '', size = 'md' }) {
  return (
    <div className={`k-stat k-stat--${size}`}>
      <span className="k-stat-label">{label}</span>
      <span className={`k-stat-value ${tone ? `k-${tone}` : ''}`}>{value}</span>
      {sub != null && sub !== '' && <span className="k-stat-sub">{sub}</span>}
    </div>
  )
}

/** kind: neutral | good | warn | bad | live | info */
export function Badge({ kind = 'neutral', children, title }) {
  return <span className={`k-badge k-badge--${kind}`} title={title}>{children}</span>
}

export function Dot({ kind = 'good' }) {
  return <span className={`k-dot k-dot--${kind}`} aria-hidden="true" />
}

export function Banner({ kind = 'warn', title, children }) {
  return (
    <div className={`k-banner k-banner--${kind}`} role="status">
      <Icon name={kind === 'bad' ? 'alert' : kind === 'info' ? 'info' : 'alert'} />
      <div>{title && <strong>{title} </strong>}{children}</div>
    </div>
  )
}

export function SectionTabs({ tabs, active, onChange, label }) {
  return (
    <div className="k-tabs" role="tablist" aria-label={label}>
      {tabs.map(t => (
        <button key={t.id} type="button" role="tab" aria-selected={active === t.id}
                className={`k-tab ${active === t.id ? 'k-tab--active' : ''}`} onClick={() => onChange(t.id)}>
          {t.label}{t.count != null && <span className="k-tab-count">{t.count}</span>}
        </button>
      ))}
    </div>
  )
}

export function Empty({ title, children, icon = 'inbox' }) {
  return (
    <div className="k-empty">
      <Icon name={icon} size={26} />
      <strong>{title}</strong>
      {children && <span>{children}</span>}
    </div>
  )
}

export function Loading({ label = 'Loading…' }) {
  return <div className="k-loading" role="status">{label}</div>
}

const PATHS = {
  overview: <><rect x="3" y="3" width="7" height="9" rx="1" /><rect x="14" y="3" width="7" height="5" rx="1" /><rect x="14" y="12" width="7" height="9" rx="1" /><rect x="3" y="16" width="7" height="5" rx="1" /></>,
  logo: <><polyline points="3 17 9 11 13 15 21 7" /><polyline points="15 7 21 7 21 13" /></>,
  alert: <><path d="M12 3 2 20h20L12 3z" /><line x1="12" y1="10" x2="12" y2="14" /><line x1="12" y1="17" x2="12" y2="17.01" /></>,
  info: <><circle cx="12" cy="12" r="9" /><line x1="12" y1="11" x2="12" y2="16" /><line x1="12" y1="8" x2="12" y2="8.01" /></>,
  inbox: <><path d="M3 13h5l2 3h4l2-3h5" /><path d="M5 5h14l2 8v6H3v-6z" /></>,
  menu: <><line x1="4" y1="7" x2="20" y2="7" /><line x1="4" y1="12" x2="20" y2="12" /><line x1="4" y1="17" x2="20" y2="17" /></>,
  out: <><path d="M15 4h4v16h-4" /><polyline points="10 8 6 12 10 16" /><line x1="6" y1="12" x2="16" y2="12" /></>,
  arrow: <><line x1="5" y1="12" x2="19" y2="12" /><polyline points="13 6 19 12 13 18" /></>,
}

export function Icon({ name, size = 16 }) {
  return (
    <svg width={size} height={size} viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2"
         strokeLinecap="round" strokeLinejoin="round" aria-hidden="true" className="k-icon">
      {PATHS[name] || PATHS.info}
    </svg>
  )
}
