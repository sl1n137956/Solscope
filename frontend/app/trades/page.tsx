'use client';

import Link from 'next/link';
import { useSearchParams } from 'next/navigation';
import { ChevronDown, ListFilter, ListTree } from 'lucide-react';
import { Fragment, Suspense, useState } from 'react';
import { formatCurrency, formatDate, formatNumber, formatPercent, formatPrice } from '../format';
import { EVENT_LABELS, formatPaperTime, formatPnl, usePaperQuery, valueTone, type EventType, type Mode, type TradeEvent } from '../forward/paper-api';
import styles from '../forward/paper.module.css';

const PAGE_SIZE = 15;
type TradeData = { mode: Mode; total: number; events: TradeEvent[] };
type StrategyData = { strategies: { id: string; name: string }[] };

export default function TradesPage() {
  return <Suspense fallback={<div className="page empty-state" role="status">Loading trade log…</div>}><TradeLog /></Suspense>;
}

function TradeLog() {
  const search = useSearchParams();
  const runId = search.get('run_id');
  const day = search.get('day');
  const [eventType, setEventType] = useState<EventType | ''>('');
  const [strategyId, setStrategyId] = useState('');
  const [offset, setOffset] = useState(0);
  const [openId, setOpenId] = useState<string | null>(null);
  const query = new URLSearchParams({ limit: String(PAGE_SIZE), offset: String(offset) });
  if (runId) query.set('run_id', runId);
  if (day) query.set('day', day);
  if (eventType) query.set('event_type', eventType);
  if (strategyId) query.set('strategy_id', strategyId);
  const { data, error, refresh } = usePaperQuery<TradeData>(`/api/trades?${query}`, offset === 0 ? 15_000 : 0);
  const { data: strategyData } = usePaperQuery<StrategyData>('/api/strategies');
  const total = data?.total ?? 0;
  const activity = data?.events ?? [];
  const filtered = !!(eventType || strategyId);

  function goTo(nextOffset: number) {
    setOffset(nextOffset);
    setOpenId(null);
  }

  function clearFilters() {
    setEventType('');
    setStrategyId('');
    goTo(0);
  }

  return (
    <div className="page">
      <header className="page-header">
        <div><h1>Trade log</h1><p>Audit signals, simulated fills, failed transactions, and paper outcomes.</p></div>
        <Link className="button" href="/forward">Forward tests</Link>
      </header>

      <section className={`panel ${styles.ledger}`} aria-labelledby="ledger-title">
        <div className={styles.ledgerHeader}>
          <div className={styles.panelHeading}>
            <div><h2 id="ledger-title">Execution activity</h2><p>{data?.mode === 'demo' ? 'Synthetic replay' : data?.mode === 'live' ? 'Live data · Paper fills' : 'Paper execution'}{day ? ` · ${day} UTC` : ''}</p></div>
          </div>
          <div className={styles.filters} aria-label="Trade log filters">
            <ListFilter size={17} aria-hidden="true" className={styles.filterIcon} />
            <span className={styles.selectWrap}>
              <select aria-label="Filter by strategy" className={styles.select} value={strategyId} onChange={(event) => { setStrategyId(event.target.value); goTo(0); }}>
                <option value="">All strategies</option>
                {strategyData?.strategies.map((entry) => <option key={entry.id} value={entry.id}>{entry.name}</option>)}
              </select>
            </span>
            <span className={styles.selectWrap}>
              <select aria-label="Filter by event" className={styles.select} value={eventType} onChange={(event) => { setEventType(event.target.value as EventType | ''); goTo(0); }}>
                <option value="">All events</option>
                {(Object.entries(EVENT_LABELS) as [EventType, string][]).map(([type, label]) => <option key={type} value={type}>{label}</option>)}
              </select>
            </span>
          </div>
        </div>
        {(day || runId) && <p className={styles.dayScope}>Calendar selection <Link className={styles.textLink} href="/trades">Show all dates and strategies</Link></p>}

        {error && <div className={`warning-banner ${styles.ledgerAlert}`} role="alert">{error} <button type="button" className={styles.textButton} onClick={refresh}>Retry</button></div>}
        {!data && !error && <div className="empty-state" role="status">Loading execution activity…</div>}
        {data && activity.length === 0 && <div className="empty-state">
          <ListTree size={21} aria-hidden="true" />
          <h3>{filtered ? 'No matching events' : 'No paper activity yet'}</h3>
          {filtered ? <button className="button" type="button" onClick={clearFilters}>Clear filters</button> :
            <p>{data.mode === 'demo' ? <>Start a demo replay from <Link className={styles.textLink} href="/forward">Forward tests</Link>.</> : 'The paper worker will log events as strategies evaluate observations.'}</p>}
        </div>}

        {activity.length > 0 && <div className="table-scroll" tabIndex={0} role="region" aria-label="Trade activity table">
          <table className={`data-table ${styles.tradeTable}`}>
            <thead><tr><th scope="col">Time (UTC)</th><th scope="col">Token</th><th scope="col">Strategy</th><th scope="col">Event</th><th scope="col">Side</th><th scope="col">Price / net P&amp;L</th><th scope="col"><span className={styles.visuallyHidden}>Details</span></th></tr></thead>
            <tbody>{activity.map((event) => {
              const id = `${event.run_id}-${event.snapshot_id}-${event.type}-${event.order_id ?? event.mint}`;
              const open = id === openId;
              const fillPrice = event.execution_price_usd ?? event.signal_price_usd;
              const lane = event.run_id.endsWith(':incumbent') ? 'Incumbent trial' : event.run_id.endsWith(':challenger') ? 'Challenger trial' : '';
              return <Fragment key={id}>
                <tr className={open ? styles.openRow : ''}>
                  <td><time dateTime={event.timestamp} title={formatDate(event.timestamp)}>{formatPaperTime(event.timestamp)}</time></td>
                  <td><div className={styles.tokenCell}><span className={styles.tokenGlyph} aria-hidden="true">{event.symbol.slice(0, 2).toUpperCase()}</span><strong>{event.symbol}</strong></div></td>
                  <td><span className={styles.cellMain}>{event.strategy_name}</span><span className={styles.cellSub}>{lane || (event.model_version ? `Model ${event.model_version.slice(0, 7)}` : event.strategy_version.slice(0, 7))}</span></td>
                  <td><span className={`${styles.eventPill} ${styles[event.type]}`}>{EVENT_LABELS[event.type]}</span></td>
                  <td><span className={event.side === 'buy' ? 'positive' : event.side === 'sell' ? styles.sell : 'muted'}>{event.side ? event.side.toUpperCase() : '—'}</span></td>
                  <td><span className={`${styles.cellMain} ${valueTone(event.pnl_usd)}`}>{event.pnl_usd != null ? formatPnl(event.pnl_usd) : formatPrice(fillPrice)}</span>{fillPrice != null && event.pnl_usd == null && <span className={styles.cellSub}>Per token</span>}</td>
                  <td><button type="button" className={styles.detailButton} aria-label={`${open ? 'Hide' : 'Show'} ${event.symbol} ${EVENT_LABELS[event.type].toLowerCase()} details`} aria-expanded={open} aria-controls={open ? `detail-${id}` : undefined} onClick={() => setOpenId(open ? null : id)}><ChevronDown size={16} aria-hidden="true" /></button></td>
                </tr>
                {open && <tr className={styles.detailRow} id={`detail-${id}`}><td colSpan={7}><TradeDetails event={event} /></td></tr>}
              </Fragment>;
            })}</tbody>
          </table>
        </div>}

        {total > 0 && <div className={styles.pagination}>
          <span aria-live="polite">{formatNumber(offset + 1)}–{formatNumber(offset + activity.length)} of {formatNumber(total)} events</span>
          <div>
            <button className="button" type="button" onClick={() => goTo(Math.max(0, offset - PAGE_SIZE))} disabled={offset === 0}>Previous</button>
            <button className="button" type="button" onClick={() => goTo(offset + PAGE_SIZE)} disabled={offset + PAGE_SIZE >= total}>Next</button>
          </div>
        </div>}
      </section>
    </div>
  );
}

const reasonLabels: Record<string, string> = {
  entry_rules: 'Entry rules met', exit_rule: 'Exit rule met', take_profit: 'Take profit', stop_loss: 'Stop loss',
  max_hold: 'Maximum holding time', position_limit_reached: 'Position limit reached',
  token_not_active: 'Token inactive', price_unavailable: 'Price unavailable',
  liquidity_below_minimum: 'Liquidity below minimum', token_age_below_minimum: 'Token too new',
  holder_concentration_over_limit_or_unknown: 'Holder concentration above limit or unknown',
  mint_authority_active_or_unknown: 'Mint authority active or unknown',
  sellability_check_failed_or_unknown: 'Sellability check failed or unknown',
  score_below_minimum_or_unknown: 'Model score below threshold or unknown',
  entry_order_expired: 'Entry order expired', exit_route_unavailable: 'Exit route unavailable',
  insufficient_paper_cash: 'Insufficient paper cash', insufficient_priority_fee_cash: 'Insufficient cash for priority fee',
  simulated_transaction_failure: 'Simulated transaction failure', confirmed_pool_loss: 'Confirmed pool loss',
  pool_rugged: 'Pool liquidity removed',
};

function TradeDetails({ event }: { event: TradeEvent }) {
  const fields: [string, string][] = [];
  if (event.reason) fields.push(['Reason', reasonLabels[event.reason] ?? event.reason.replaceAll('_', ' ')]);
  if (event.signal_at) fields.push(['Signal time', formatDate(event.signal_at)]);
  if (event.observed_at) fields.push(['Market observation', formatDate(event.observed_at)]);
  if (event.fill_eligible_at) fields.push(['Eligible after', formatDate(event.fill_eligible_at)]);
  if (event.type === 'filled' && event.signal_at) {
    const lag = Math.round((Date.parse(event.timestamp) - Date.parse(event.signal_at)) / 1000);
    fields.push(['Simulated fill delay', `${formatNumber(lag)} sec`]);
  }
  if (event.entry_at) fields.push(['Entry time', formatDate(event.entry_at)]);
  if (event.exit_at) fields.push(['Exit time', formatDate(event.exit_at)]);
  if (event.signal_price_usd != null) fields.push(['Signal price', formatPrice(event.signal_price_usd)]);
  if (event.mid_price_usd != null) fields.push(['Observed price', formatPrice(event.mid_price_usd)]);
  if (event.execution_price_usd != null) fields.push(['Simulated price', formatPrice(event.execution_price_usd)]);
  if (event.settlement_usd != null) fields.push(['Settlement', formatCurrency(event.settlement_usd)]);
  if (event.priority_fee_usd != null) fields.push(['Priority fee', formatCurrency(event.priority_fee_usd)]);
  if (event.dex_fee_usd != null) fields.push(['DEX fee', formatCurrency(event.dex_fee_usd)]);
  if (event.slippage_usd != null) fields.push(['Slippage', formatCurrency(event.slippage_usd)]);
  if (event.liquidity_usd != null) fields.push(['Pool liquidity', formatCurrency(event.liquidity_usd)]);
  if (event.quantity != null) fields.push(['Quantity', formatNumber(event.quantity)]);
  if (event.entry_cost_usd != null) fields.push(['Entry cost', formatCurrency(event.entry_cost_usd)]);
  if (event.exit_proceeds_usd != null) fields.push(['Exit proceeds', formatCurrency(event.exit_proceeds_usd)]);
  if (event.return_pct != null) fields.push(['Trade return', formatPercent(event.return_pct, true)]);
  if (event.holding_minutes != null) fields.push(['Held', `${event.holding_minutes.toFixed(1)} min`]);
  if (event.will_retry != null) fields.push(['Pending retry', event.will_retry ? 'Yes' : 'No']);
  if (event.attempt) fields.push(['Attempt', formatNumber(event.attempt)]);
  if (event.score != null) fields.push(['Model score', event.score.toFixed(3)]);
  if (event.model_version) fields.push(['Model version', event.model_version]);
  if (event.entry_order_id) fields.push(['Entry order ID', event.entry_order_id]);
  if (event.order_id) fields.push(['Order ID', event.order_id]);
  if (event.signal_snapshot_id != null) fields.push(['Signal snapshot ID', formatNumber(event.signal_snapshot_id)]);
  fields.push(['Snapshot ID', formatNumber(event.snapshot_id)], ['Mint', event.mint], ['Pool', event.pool]);
  return <dl className={styles.details}>{fields.map(([label, value]) => <div key={label}><dt>{label}</dt><dd>{value}</dd></div>)}</dl>;
}
