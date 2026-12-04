'use client';

import {
  Activity, ArrowDown, ArrowUp, ArrowUpDown, ChevronLeft, ChevronRight, CircleAlert,
  Clock3, Copy, Database, Droplets, FlaskConical, Layers3, RefreshCw, Search,
  ShieldCheck, TriangleAlert, X, Zap,
} from 'lucide-react';
import { useCallback, useEffect, useMemo, useRef, useState } from 'react';
import type { CSSProperties, ReactNode } from 'react';
import { apiFetch } from '../api-client';
import type { FeedPayload, TokenSnapshot } from '../feed-types';
import { formatCompact, formatCurrency, formatDate, formatNumber, formatPercent, formatPrice } from '../format';
import { DataCoverage } from './DataCoverage';
import { MarketActivity } from './MarketActivity';
import { TokenAvatar } from './TokenAvatar';
import './token-feed.css';

const HOUR = 3_600_000;
const PAGE_SIZE = 12;
const unknown = '—';

type Filter = 'all' | 'qualified' | 'flagged' | 'inactive';
type QuoteField = 'price_usd' | 'liquidity_usd' | 'volume_24h_usd';
type QuoteDirection = 'up' | 'down';
const quoteFields: QuoteField[] = ['price_usd', 'liquidity_usd', 'volume_24h_usd'];
type Column = 'symbol' | 'age' | 'price_usd' | 'price_change_5m_pct' | 'liquidity_usd' |
  'volume_24h_usd' | 'holder_count' | 'top_holder_pct' | 'model_score' | 'screen';

const filters: { key: Filter; label: string }[] = [
  { key: 'all', label: 'All tokens' },
  { key: 'qualified', label: 'Safety pass' },
  { key: 'flagged', label: 'Flagged' },
  { key: 'inactive', label: 'Inactive' },
];

const columns: { key: Column; label: string; numeric?: boolean }[] = [
  { key: 'symbol', label: 'Token' },
  { key: 'age', label: 'Age', numeric: true },
  { key: 'price_usd', label: 'Price', numeric: true },
  { key: 'price_change_5m_pct', label: '5m change', numeric: true },
  { key: 'liquidity_usd', label: 'Liquidity', numeric: true },
  { key: 'volume_24h_usd', label: 'Vol (24h)', numeric: true },
  { key: 'holder_count', label: 'Holders', numeric: true },
  { key: 'top_holder_pct', label: 'Top holders', numeric: true },
  { key: 'model_score', label: 'Model score', numeric: true },
  { key: 'screen', label: 'Safety' },
];

function inactive(token: TokenSnapshot) {
  return token.status === 'inactive' || token.status === 'rugged';
}

function filterToken(token: TokenSnapshot, filter: Filter) {
  if (filter === 'qualified') return token.passes_safety;
  if (filter === 'inactive') return inactive(token);
  if (filter === 'flagged') return !token.passes_safety && !inactive(token);
  return true;
}

function ageMs(token: TokenSnapshot, referenceTime: string | null) {
  if (!referenceTime || !token.first_pool_at) return null;
  const age = Date.parse(referenceTime) - Date.parse(token.first_pool_at);
  return Number.isFinite(age) && age >= 0 ? age : null;
}

function formatAge(age: number | null) {
  if (age === null) return unknown;
  const minutes = Math.floor(age / 60_000);
  if (minutes < 60) return `${minutes}m`;
  const hours = Math.floor(minutes / 60);
  if (hours < 24) return `${hours}h ${minutes % 60}m`;
  return `${Math.floor(hours / 24)}d ${hours % 24}h`;
}

function compactDollars(value: number | null | undefined) {
  return value == null ? unknown : `$${formatCompact(value)}`;
}

function screen(token: TokenSnapshot) {
  if (token.status === 'rugged') return { label: 'Rugged', style: 'pill-negative' };
  if (token.status === 'inactive') return { label: 'Inactive', style: '' };
  if (token.is_stale) return { label: 'Stale', style: 'pill-warning' };
  if (token.passes_safety) return { label: 'Pass', style: 'pill-positive' };
  return { label: 'Flagged', style: 'pill-warning' };
}

function SafetyBadge({ token }: { token: TokenSnapshot }) {
  const { label, style } = screen(token);
  return (
    <span className={`pill ${style}`}>
      {label === 'Pass' && <ShieldCheck size={13} aria-hidden="true" />}
      {label}
    </span>
  );
}

function MarketStats({ data }: { data: FeedPayload | null }) {
  return (
    <div className="metric-grid market-metrics">
      <MarketMetric Icon={Layers3} tone="violet" label="Tracked tokens" value={formatNumber(data?.summary.tracked)} detail="All observed mints" />
      <MarketMetric Icon={Zap} tone="amber" label="New launches" value={formatNumber(data?.summary.launches_24h)} detail="Last 24 hours" />
      <MarketMetric Icon={Droplets} tone="blue" label="Median liquidity" value={compactDollars(data?.summary.median_liquidity)} detail="Across active tokens" />
      <MarketMetric Icon={ShieldCheck} tone="green" label="Safety pass" value={formatNumber(data?.summary.qualified)} detail="Eligible for paper entry" />
    </div>
  );
}

function MarketMetric({
  Icon, tone, label, value, detail,
}: {
  Icon: typeof Activity; tone: string; label: string; value: string; detail: string;
}) {
  return (
    <article className="metric-card market-metric">
      <div className="market-metric-label">
        <span className={`market-metric-icon metric-${tone}`}><Icon size={15} strokeWidth={1.75} aria-hidden="true" /></span>
        <span>{label}</span>
      </div>
      <strong className="market-metric-value">{value}</strong>
      <div className="market-metric-detail">{detail}</div>
    </article>
  );
}

const axisClock = new Intl.DateTimeFormat('en-GB', { hour: '2-digit', minute: '2-digit', timeZone: 'UTC' });

function LaunchActivity({ data }: { data: FeedPayload | null }) {
  const end = data?.updated_at ? Date.parse(data.updated_at) : null;
  const start = end === null || Number.isNaN(end) ? null : end - 24 * HOUR;
  const bins = Array.from({ length: 24 }, () => 0);
  if (start !== null) {
    for (const token of data?.tokens ?? []) {
      if (!token.first_pool_at) continue;
      const time = Date.parse(token.first_pool_at);
      if (time >= start && time <= start + 24 * HOUR) {
        bins[Math.min(23, Math.floor((time - start) / HOUR))] += 1;
      }
    }
  }
  const scaleMax = Math.max(1, ...bins);
  return (
    <section className="panel launch-panel" aria-labelledby="launch-activity-heading">
      <div className="insight-head">
        <div className="insight-title"><Activity size={17} strokeWidth={1.7} aria-hidden="true" /><h2 id="launch-activity-heading">Launch activity</h2></div>
        <span className="insight-period">24 hours · UTC</span>
      </div>
      {start === null ? (
        <p className="insight-empty">Launch activity appears after the first snapshot.</p>
      ) : (
        <>
          <div className="launch-plot">
            <div className="launch-axis-y" aria-hidden="true"><span>{scaleMax}</span><span>0</span></div>
            <div className="launch-bars" role="img" aria-label={`Hourly launch counts from oldest to newest: ${bins.join(', ')}`}>
              {bins.map((count, index) => (
                <span
                  className={`launch-bin ${count === 0 ? 'launch-bin-empty' : ''} ${index === 23 ? 'launch-bin-last' : ''}`}
                  key={index}
                  title={`${axisClock.format(start + index * HOUR)} UTC · ${count} launch${count === 1 ? '' : 'es'}`}
                  style={{ '--launch-height': `${(count / scaleMax) * 100}%` } as CSSProperties}
                />
              ))}
            </div>
          </div>
          <div className="launch-axis-x" aria-hidden="true">
            {[0, 6, 12, 18, 24].map((offset) => <span key={offset}>{axisClock.format(start + offset * HOUR)}</span>)}
          </div>
        </>
      )}
    </section>
  );
}

function SafetyOverview({ data }: { data: FeedPayload | null }) {
  const inactiveCount = data?.tokens.filter(inactive).length ?? 0;
  const count = data?.summary.tracked ?? 0;
  const qualified = data?.summary.qualified ?? 0;
  const buckets = [
    { label: 'Safety pass', value: qualified, tone: 'clear' },
    { label: 'Flagged or pending', value: Math.max(0, count - qualified - inactiveCount), tone: 'watch' },
    { label: 'Inactive or rugged', value: inactiveCount, tone: 'inactive' },
  ];
  return (
    <section className="panel safety-panel" aria-labelledby="safety-overview-heading">
      <div className="insight-head">
        <div className="insight-title"><ShieldCheck size={17} strokeWidth={1.7} aria-hidden="true" /><h2 id="safety-overview-heading">Safety screening</h2></div>
        {count > 0 && <span className="insight-period">{formatNumber(count)} tracked</span>}
      </div>
      <div className="safety-scale" aria-hidden="true">
        {buckets.filter(({ value }) => value > 0).map(({ value, tone }) => (
          <span key={tone} className={`safety-${tone}`} style={{ flexGrow: value }} />
        ))}
      </div>
      <dl className="safety-breakdown">
        {buckets.map(({ label, value, tone }) => (
          <div key={tone}>
            <dt><i className={`safety-${tone}`} aria-hidden="true" />{label}</dt>
            <dd>{data ? formatNumber(value) : unknown}</dd>
          </div>
        ))}
      </dl>
    </section>
  );
}

function SortIcon({ active, descending }: { active: boolean; descending: boolean }) {
  const Icon = active ? descending ? ArrowDown : ArrowUp : ArrowUpDown;
  return <Icon size={12} aria-hidden="true" className={active ? 'sort-active' : 'sort-idle'} />;
}

function SnapshotInspector({ token, onClose }: { token: TokenSnapshot; onClose: () => void }) {
  const ref = useRef<HTMLDialogElement>(null);
  const [copied, setCopied] = useState(false);
  const demo = token.source === 'demo';
  useEffect(() => {
    ref.current?.showModal();
  }, []);

  async function copyMint() {
    try {
      await navigator.clipboard.writeText(token.mint);
      setCopied(true);
    } catch {
      setCopied(false);
    }
  }

  function closeBackdrop(event: React.MouseEvent<HTMLDialogElement>) {
    if (event.target !== event.currentTarget) return;
    const bounds = event.currentTarget.getBoundingClientRect();
    if (event.clientX < bounds.left || event.clientX > bounds.right ||
        event.clientY < bounds.top || event.clientY > bounds.bottom) {
      onClose();
    }
  }

  const authorities = (revoked: boolean | null) => revoked === null ? 'Unknown' : revoked ? 'Revoked' : 'Enabled';
  const marketUrl = token.market_url?.startsWith('https://') ? token.market_url : null;
  return (
    <dialog
      ref={ref}
      className="token-inspector"
      aria-labelledby="inspection-title"
      onCancel={(event) => { event.preventDefault(); onClose(); }}
      onClick={closeBackdrop}
    >
      <header className="inspection-header">
        <TokenAvatar symbol={token.symbol} demo={demo} />
        <div><h2 id="inspection-title">{token.symbol}</h2><p>{token.name}</p></div>
        <button type="button" autoFocus onClick={onClose} aria-label="Close token details" className="button button-icon"><X size={17} /></button>
      </header>
      <div className="inspection-body">
        <div className="inspection-status"><SafetyBadge token={token} />{demo && <span className="pill pill-violet">Demo snapshot</span>}</div>
        <div className="mint-field">
          <div><span>Mint address</span><code>{token.mint}</code></div>
          <button className="button button-icon" type="button" onClick={copyMint} aria-label={copied ? 'Mint copied' : 'Copy mint address'} title={copied ? 'Copied' : 'Copy mint'}>
            <Copy size={15} aria-hidden="true" />
          </button>
          <span className="sr-only" role="status">{copied ? 'Mint address copied.' : ''}</span>
        </div>
        <h3>Latest snapshot</h3>
        <dl className="inspection-grid">
          <Detail label="Price" value={formatPrice(token.price_usd)} />
          <Detail label="Liquidity" value={formatCurrency(token.liquidity_usd)} />
          <Detail label="Volume (24h)" value={formatCurrency(token.volume_24h_usd)} />
          <Detail label="Volume (1h)" value={formatCurrency(token.volume_1h_usd)} />
          <Detail label="Holders" value={formatNumber(token.holder_count)} />
          <Detail label="Top-holder concentration" value={formatPercent(token.top_holder_pct)} />
          <Detail label="Mint authority" value={authorities(token.mint_authority_revoked)} />
          <Detail label="Freeze authority" value={authorities(token.freeze_authority_revoked)} />
          <Detail label="Honeypot screen" value={token.honeypot} />
          <Detail label="Observed sells (5m)" value={formatNumber(token.sell_count_5m)} />
          <Detail label="Model score" value={token.model_score == null ? unknown : formatPercent(token.model_score * 100)} />
          <Detail label="Pool venue" value={marketUrl ? <a href={marketUrl} target="_blank" rel="noreferrer">{token.venue || 'View pool'}</a> : token.venue ?? unknown} />
          <Detail label="First pool" value={formatDate(token.first_pool_at)} />
          <Detail label="Observed" value={formatDate(token.observed_at)} />
          <Detail label="Recorded" value={formatDate(token.recorded_at)} />
          <Detail label="Available to strategies" value={formatDate(token.available_at)} />
          <Detail label="Pool address" value={token.pool ? <code>{token.pool}</code> : unknown} />
        </dl>
        <p className="inspection-note">The honeypot screen uses observable sell activity and token controls. A pass cannot guarantee a future sale.</p>
      </div>
    </dialog>
  );
}

function Detail({ label, value }: { label: string; value: ReactNode }) {
  return <div><dt>{label}</dt><dd>{value}</dd></div>;
}

function quoteChanges(previous: FeedPayload | null, next: FeedPayload) {
  const changes = new Map<string, Partial<Record<QuoteField, QuoteDirection>>>();
  if (!previous || previous.mode !== next.mode || next.mode !== 'live') return changes;
  const prior = new Map(previous.tokens.map((token) => [token.mint, token]));
  for (const token of next.tokens) {
    const before = prior.get(token.mint);
    if (!before || before.id === token.id || before.pool !== token.pool) continue;
    const directions: Partial<Record<QuoteField, QuoteDirection>> = {};
    for (const field of quoteFields) {
      if (token[field] !== null && before[field] !== null && token[field] !== before[field]) {
        directions[field] = token[field] > before[field] ? 'up' : 'down';
      }
    }
    changes.set(token.mint, directions);
  }
  return changes;
}

function Quote({
  value, direction,
}: { value: string; direction?: QuoteDirection }) {
  return <span className={`quote-value ${direction ? `quote-${direction}` : ''}`}>{value}</span>;
}

function sortValue(token: TokenSnapshot, column: Column, reference: string | null) {
  if (column === 'age') return ageMs(token, reference);
  if (column === 'symbol') return token.symbol.toUpperCase();
  if (column === 'screen') return screen(token).label;
  return token[column];
}

export function TokenFeed({ initial }: { initial: FeedPayload | null }) {
  const [data, setData] = useState(initial);
  const [error, setError] = useState(false);
  const [refreshing, setRefreshing] = useState(!initial);
  const [query, setQuery] = useState('');
  const [filter, setFilter] = useState<Filter>('all');
  const [sort, setSort] = useState<{ column: Column; descending: boolean }>({ column: 'age', descending: false });
  const [page, setPage] = useState(1);
  const [selected, setSelected] = useState<TokenSnapshot | null>(null);
  const request = useRef<AbortController | null>(null);
  const previousData = useRef(initial);
  const [quoteDirections, setQuoteDirections] = useState(
    () => new Map<string, Partial<Record<QuoteField, QuoteDirection>>>(),
  );

  const refresh = useCallback(async () => {
    request.current?.abort();
    const controller = new AbortController();
    request.current = controller;
    setRefreshing(true);
    try {
      const response = await apiFetch('/api/tokens', {
        cache: 'no-store',
        signal: AbortSignal.any([controller.signal, AbortSignal.timeout(10_000)]),
      });
      if (!response.ok) throw new Error('Feed unavailable');
      const payload: FeedPayload = await response.json();
      if (!controller.signal.aborted) {
        setQuoteDirections(quoteChanges(previousData.current, payload));
        previousData.current = payload;
        setData(payload);
        setError(false);
      }
    } catch {
      if (!controller.signal.aborted) setError(true);
    } finally {
      if (!controller.signal.aborted) setRefreshing(false);
    }
  }, []);

  useEffect(() => {
    if (!initial) void refresh();
    const timer = window.setInterval(() => void refresh(), 30_000);
    return () => {
      window.clearInterval(timer);
      request.current?.abort();
    };
  }, [initial, refresh]);

  const hasScores = data?.tokens.some(({ model_score }) => model_score != null);
  const shownColumns = columns.filter(({ key }) => key !== 'model_score' || hasScores);
  const reference = data?.updated_at ?? null;
  const results = useMemo(() => {
    const needle = query.trim().toLowerCase();
    return (data?.tokens ?? []).filter((token) => {
      const matchesQuery = !needle || `${token.symbol} ${token.name} ${token.mint}`.toLowerCase().includes(needle);
      return matchesQuery && filterToken(token, filter);
    }).sort((left, right) => {
      const a = sortValue(left, sort.column, reference);
      const b = sortValue(right, sort.column, reference);
      if (a == null) return b == null ? 0 : 1;
      if (b == null) return -1;
      const comparison = typeof a === 'number' && typeof b === 'number' ? a - b : String(a).localeCompare(String(b));
      return sort.descending ? -comparison : comparison;
    });
  }, [data, filter, query, reference, sort]);

  const maxPage = Math.max(1, Math.ceil(results.length / PAGE_SIZE));
  const visiblePage = Math.min(page, maxPage);
  const pageStart = (visiblePage - 1) * PAGE_SIZE;
  const pageRows = results.slice(pageStart, pageStart + PAGE_SIZE);
  const snapshotTime = reference && !Number.isNaN(Date.parse(reference))
    ? `${new Date(reference).toISOString().slice(11, 19)} UTC` : null;

  function changeSort(column: Column) {
    setPage(1);
    setSort((current) => ({
      column,
      descending: current.column === column
        ? !current.descending
        : column !== 'age' && column !== 'symbol' && column !== 'screen',
    }));
  }

  return (
    <div className="page token-feed">
      <div className="feed-top-line">
        <span className="network-label"><i className="solana-symbol" aria-hidden="true" />Solana</span>
        {data && <span className={`pill ${data.mode === 'demo' ? 'pill-violet' : 'pill-positive'}`}>
          {data.mode === 'demo' ? <FlaskConical size={13} aria-hidden="true" /> : <span className="feed-live-indicator" aria-hidden="true" />}
          {data.mode === 'demo' ? 'Demo data' : 'Live collection'}
        </span>}
      </div>
      <header className="page-header feed-page-header">
        <div>
          <h1>Live token feed</h1>
          <p>Track Solana launches, pool activity, and safety signals.</p>
        </div>
        <button className="button feed-refresh" type="button" onClick={() => void refresh()} disabled={refreshing}>
          <RefreshCw size={15} aria-hidden="true" className={refreshing ? 'is-spinning' : ''} />
          {refreshing ? 'Refreshing' : 'Refresh'}
        </button>
      </header>
      {error && (
        <div className="warning-banner feed-error" role="status"><CircleAlert size={17} aria-hidden="true" />
          {data ? 'Refresh failed. Showing the last successful snapshot.' : 'The token feed is unavailable. Retry once the API is running.'}
        </div>
      )}

      <MarketActivity />
      <MarketStats data={data} />
      <div className="feed-insights">
        <LaunchActivity data={data} />
        <SafetyOverview data={data} />
      </div>

      <DataCoverage />

      <section className="panel scanner-panel" aria-labelledby="scanner-heading">
        <div className="scanner-heading">
          <div className="insight-title"><Database size={17} strokeWidth={1.65} aria-hidden="true" /><h2 id="scanner-heading">Token scanner</h2></div>
          {snapshotTime && <span className="scanner-time" title={formatDate(reference)}><Clock3 size={14} aria-hidden="true" /> Snapshot · {snapshotTime}</span>}
        </div>
        <div className="scanner-toolbar">
          <div className="feed-filters" role="group" aria-label="Filter tokens by safety status">
            {filters.map(({ key, label }) => (
              <button type="button" key={key} onClick={() => { setFilter(key); setPage(1); }} aria-pressed={filter === key}>
                {label}
              </button>
            ))}
          </div>
          <div className="scanner-search">
            <Search size={16} aria-hidden="true" />
            <input
              type="search"
              value={query}
              placeholder="Search token or mint"
              aria-label="Search token or mint"
              onChange={(event) => { setQuery(event.target.value); setPage(1); }}
            />
          </div>
        </div>
        <div className="table-scroll" role="region" aria-label="Token snapshot table" tabIndex={0}>
          <table className="data-table feed-table">
            <thead>
              <tr>
                {shownColumns.map(({ key, label, numeric }) => (
                  <th key={key} scope="col" className={numeric ? 'numeric' : undefined}
                    aria-sort={sort.column === key ? sort.descending ? 'descending' : 'ascending' : undefined}>
                    <button type="button" onClick={() => changeSort(key)}>
                      {label}<SortIcon active={sort.column === key} descending={sort.descending} />
                    </button>
                  </th>
                ))}
              </tr>
            </thead>
            <tbody>
              {pageRows.map((token) => (
                <tr key={token.mint}>
                  <td>
                    <button className="token-identity" type="button" onClick={() => setSelected(token)} aria-label={`View ${token.symbol} snapshot`}>
                      <TokenAvatar symbol={token.symbol} demo={token.source === 'demo'} />
                      <span><strong>{token.symbol}</strong><small>{token.name}</small></span>
                    </button>
                  </td>
                  <td className="numeric">{formatAge(ageMs(token, reference))}</td>
                  <td className="numeric">
                    <Quote key={token.id} value={formatPrice(token.price_usd)} direction={quoteDirections.get(token.mint)?.price_usd} />
                  </td>
                  <td className={`numeric ${token.price_change_5m_pct == null ? '' : token.price_change_5m_pct > 0 ? 'positive' : token.price_change_5m_pct < 0 ? 'negative' : ''}`}>
                    {formatPercent(token.price_change_5m_pct, true)}
                  </td>
                  <td className="numeric">
                    <Quote key={token.id} value={compactDollars(token.liquidity_usd)} direction={quoteDirections.get(token.mint)?.liquidity_usd} />
                  </td>
                  <td className="numeric">
                    <Quote key={token.id} value={compactDollars(token.volume_24h_usd)} direction={quoteDirections.get(token.mint)?.volume_24h_usd} />
                  </td>
                  <td className="numeric">{formatNumber(token.holder_count)}</td>
                  <td className="numeric">{formatPercent(token.top_holder_pct)}</td>
                  {hasScores && <td className="numeric">{token.model_score == null ? unknown : formatPercent(token.model_score * 100)}</td>}
                  <td><SafetyBadge token={token} /></td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
        {pageRows.length === 0 && (
          <div className="empty-state scanner-empty">
            {error && !data ? <><TriangleAlert size={18} aria-hidden="true" /><strong>Unable to load token snapshots</strong></>
              : refreshing && !data ? <><RefreshCw size={18} className="is-spinning" aria-hidden="true" /><strong>Loading token snapshots</strong></>
              : <><Search size={19} aria-hidden="true" /><strong>{data?.tokens.length ? 'No tokens match these filters' : 'No token snapshots yet'}</strong>
                <p>{data?.tokens.length ? 'Try another search or safety filter.' : 'Snapshots appear here after collection.'}</p></>}
          </div>
        )}
        {results.length > 0 && (
          <footer className="scanner-footer">
            <span>{formatNumber(pageStart + 1)}–{formatNumber(pageStart + pageRows.length)} of {formatNumber(results.length)} tokens</span>
            <div className="scanner-pagination" aria-label="Token pages">
              <button type="button" className="button button-icon" disabled={visiblePage === 1}
                aria-label="Previous page" onClick={() => setPage(visiblePage - 1)}><ChevronLeft size={17} /></button>
              <span aria-current="page">{visiblePage} / {maxPage}</span>
              <button type="button" className="button button-icon" disabled={visiblePage >= maxPage}
                aria-label="Next page" onClick={() => setPage(visiblePage + 1)}><ChevronRight size={17} /></button>
            </div>
          </footer>
        )}
      </section>
      {selected && <SnapshotInspector token={selected} onClose={() => setSelected(null)} />}
    </div>
  );
}
