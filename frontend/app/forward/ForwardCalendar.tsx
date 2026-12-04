'use client';

import Link from 'next/link';
import { CalendarDays, CircleAlert, ReceiptText } from 'lucide-react';
import { useState } from 'react';
import { formatCurrency, formatNumber, formatPrice } from '../format';
import { EVENT_LABELS, formatPaperTime, formatPnl, usePaperQuery, valueTone, type Mode, type PaperRun, type TradeEvent } from './paper-api';
import styles from './calendar.module.css';

type DayStatus = 'traded' | 'no_trades' | 'missing' | 'outside_run';
interface DayEvidence {
  date: string;
  status: DayStatus;
  snapshots: number;
  priced_snapshots: number;
  first_seen_at: string | null;
  last_seen_at: string | null;
  events: number;
  signals: number;
  fills: number;
  failures: number;
  blocked: number;
  cancelled: number;
  settled_trades: number;
  winners: number;
  losers: number;
  settled_pnl_usd: number | null;
  net_realized_usd: number | null;
  gross_settled_usd: number | null;
  gross_attributed_trades: number;
  dex_fees_usd: number;
  slippage_usd: number;
  priority_fees_usd: number;
  failed_priority_fees_usd: number;
  failed_entry_fees_usd: number;
  open_positions: { symbol: string; mint: string; entry_order_id: string; opened_at: string; entry_cost_usd: number; quantity: number }[];
}

const statusNames: Record<DayStatus, string> = {
  traded: 'Settled trades', no_trades: 'No settled trades', missing: 'Missing data', outside_run: 'Outside portfolio period',
};
const compactUsd = new Intl.NumberFormat('en-US', { style: 'currency', currency: 'USD', notation: 'compact', signDisplay: 'exceptZero', maximumFractionDigits: 2 });
const monthFormat = new Intl.DateTimeFormat('en-US', { month: 'long', year: 'numeric', timeZone: 'UTC' });
const dayFormat = new Intl.DateTimeFormat('en-US', { month: 'long', day: 'numeric', year: 'numeric', timeZone: 'UTC' });
const clockFormat = new Intl.DateTimeFormat('en-US', { hour: 'numeric', minute: '2-digit', timeZone: 'UTC' });
const weekDays = ['Mon', 'Tue', 'Wed', 'Thu', 'Fri', 'Sat', 'Sun'];

function firstOfMonth(month: string) {
  return new Date(`${month}-01T00:00:00.000Z`);
}

function shiftMonth(month: string, offset: number) {
  const date = firstOfMonth(month);
  date.setUTCMonth(date.getUTCMonth() + offset);
  return date.toISOString().slice(0, 7);
}

function dayClass(day: DayEvidence) {
  if (day.status === 'missing') return styles.missing;
  if (day.status === 'outside_run') return styles.outside;
  if (day.net_realized_usd && day.net_realized_usd > 0) return styles.gain;
  if (day.net_realized_usd && day.net_realized_usd < 0) return styles.loss;
  return day.status === 'no_trades' ? styles.noTrades : styles.flat;
}

export function ForwardCalendar({ run, mode }: { run: PaperRun; mode: Mode }) {
  const latestMonth = (run.latest_at ?? run.started_at).slice(0, 7);
  const activeMonth = mode === 'demo' ? latestMonth : new Date().toISOString().slice(0, 7);
  const [monthOverride, setMonthOverride] = useState<string | null>(null);
  const [dateOverride, setDateOverride] = useState<string | null>(null);
  const month = monthOverride ?? latestMonth;
  const monthDate = firstOfMonth(month);
  const params = new URLSearchParams({ run_id: run.run_id, month });
  const { data, error, refresh } = usePaperQuery<{ days: DayEvidence[] }>(`/api/forward/calendar?${params}`, mode === 'live' && month !== activeMonth ? 0 : 15_000);
  const days = data?.days ?? [];
  const selected = days.find((day) => day.date === dateOverride) ?? days.filter((day) => day.status === 'traded').at(-1)
    ?? days.filter((day) => day.snapshots > 0).at(-1) ?? days.find((day) => day.date === run.started_at.slice(0, 10)) ?? days[0];
  const firstWeekOffset = (monthDate.getUTCDay() + 6) % 7;

  function changeMonth(offset: number) {
    setMonthOverride(shiftMonth(month, offset));
    setDateOverride(null);
  }

  return <section className={`panel ${styles.calendarPanel}`} aria-labelledby="calendar-title">
    <div className={styles.header}>
      <div className={styles.heading}><span className={styles.headingIcon}><CalendarDays size={18} aria-hidden="true" /></span><div><h2 id="calendar-title">Paper P&amp;L calendar</h2><p>Daily realized results and execution evidence · UTC</p></div></div>
      <div className={styles.monthControl} aria-label="Calendar month">
        <button type="button" className="button" onClick={() => changeMonth(-1)} disabled={month <= run.started_at.slice(0, 7)}>Previous</button>
        <strong aria-live="polite">{monthFormat.format(monthDate)}</strong>
        <button type="button" className="button" onClick={() => changeMonth(1)} disabled={month >= activeMonth}>Next</button>
      </div>
    </div>
    {error && <p className="warning-banner" role="alert">{error} <button className={`button ${styles.retry}`} type="button" onClick={refresh}>Retry</button></p>}
    {!data && !error && <div className="empty-state" role="status">Loading daily evidence…</div>}
    {data && <div className={styles.content}>
      <div>
        <div className={styles.grid} aria-label="Daily paper results">
          {weekDays.map((label) => <span className={styles.weekDay} key={label}>{label}</span>)}
          {Array.from({ length: firstWeekOffset }, (_, index) => <span key={`offset-${index}`} aria-hidden="true" />)}
          {days.map((day) => <button key={day.date} type="button" className={`${styles.day} ${dayClass(day)}`} aria-pressed={selected?.date === day.date}
            aria-label={`${dayFormat.format(new Date(`${day.date}T00:00:00Z`))}, ${statusNames[day.status]}${day.net_realized_usd == null ? '' : `, ${formatPnl(day.net_realized_usd)}`}`}
            onClick={() => setDateOverride(day.date)}>
            <span>{Number(day.date.slice(-2))}</span>
            <strong>{day.net_realized_usd != null ? compactUsd.format(day.net_realized_usd) : day.status === 'missing' ? 'Gap' : '—'}</strong>
          </button>)}
        </div>
        <div className={styles.legend} aria-label="Calendar colors">
          <span className={styles.gain}>Gain</span><span className={styles.loss}>Loss</span><span className={styles.noTrades}>No settled trades</span><span className={styles.missing}>Missing data</span>
        </div>
      </div>
      {selected && <DailyEvidence key={selected.date} mode={mode} runId={run.run_id} evidence={selected} />}
    </div>}
  </section>;
}

function DailyEvidence({ mode, runId, evidence }: { mode: Mode; runId: string; evidence: DayEvidence }) {
  const observed = evidence.status === 'traded' || evidence.status === 'no_trades';
  const fullDate = dayFormat.format(new Date(`${evidence.date}T00:00:00Z`));
  return <aside className={styles.evidence} aria-label={`Evidence for ${fullDate}`}>
    <div className={styles.evidenceHeader}>
      <div><h3>{fullDate}</h3><p>{statusNames[evidence.status]}</p></div>
      {observed && <strong className={valueTone(evidence.net_realized_usd)}>{formatPnl(evidence.net_realized_usd)}</strong>}
    </div>
    {!observed ? <div className={styles.gapNote}><CircleAlert size={16} aria-hidden="true" /><p>{evidence.status === 'outside_run' ? 'This date is outside the portfolio’s tracking period.' : evidence.snapshots > 0 ? `${formatNumber(evidence.snapshots)} snapshots came through without a usable market quote or execution event.` : 'No portfolio snapshots were processed on this date.'}</p></div> : <>
      <div className={styles.evidenceFacts}>
        <div><strong>{formatNumber(evidence.snapshots)}</strong><span>Snapshots</span></div>
        <div><strong>{formatNumber(evidence.settled_trades)}</strong><span>Settled trades</span></div>
        <div><strong>{formatNumber(evidence.failures)}</strong><span>Failed fills</span></div>
        <div><strong>{formatNumber(evidence.open_positions.length)}</strong><span>Open positions</span></div>
      </div>
      <p className={styles.coverage}>{formatNumber(evidence.priced_snapshots)} priced snapshots · {clockFormat.format(new Date(evidence.first_seen_at!))}–{clockFormat.format(new Date(evidence.last_seen_at!))} UTC</p>
      {evidence.settled_trades < 100 && <p className={styles.confidence}>Confidence warning · fewer than 100 settled trades</p>}
      <details className={styles.dayDetails}>
        <summary><ReceiptText size={15} aria-hidden="true" /> Execution costs</summary>
        <dl className={styles.costs}>
          <div><dt>Gross settled P&amp;L estimate</dt><dd>{formatPnl(evidence.gross_settled_usd)}</dd></div>
          <div><dt>DEX fees</dt><dd>{formatCurrency(evidence.dex_fees_usd)}</dd></div>
          <div><dt>Priority fees on fills</dt><dd>{formatCurrency(Math.max(0, evidence.priority_fees_usd - evidence.failed_priority_fees_usd))}</dd></div>
          <div><dt>Priority fees on failed attempts</dt><dd>{formatCurrency(evidence.failed_priority_fees_usd)}</dd></div>
          <div><dt>Slippage estimate</dt><dd>{formatCurrency(evidence.slippage_usd)}</dd></div>
        </dl>
        {evidence.gross_attributed_trades > 0 && <p className={styles.coverage}>Gross estimate uses observed mid prices and recorded quantities for {formatNumber(evidence.gross_attributed_trades)} settled {evidence.gross_attributed_trades === 1 ? 'trade' : 'trades'}.</p>}
        <p className={styles.coverage}>Daily realized P&amp;L includes trade costs and failed entry fees.</p>
      </details>
      <details className={styles.dayDetails}>
        <summary>Open after the final observation</summary>
        {evidence.open_positions.length ? <ul className={styles.positionList}>{evidence.open_positions.map((position) => <li key={position.entry_order_id}><div><strong>{position.symbol}</strong><span>{formatPaperTime(position.opened_at)} UTC</span></div><span>{formatCurrency(position.entry_cost_usd)} entry cost</span></li>)}</ul> : <p className={styles.coverage}>No positions were open.</p>}
      </details>
      {evidence.events > 0 && <DayActivity evidence={evidence} runId={runId} mode={mode} />}
    </>}
  </aside>;
}

function DayActivity({ evidence, runId, mode }: { evidence: DayEvidence; runId: string; mode: Mode }) {
  const params = new URLSearchParams({ run_id: runId, day: evidence.date });
  const { data, error } = usePaperQuery<{ events: TradeEvent[] }>(`/api/trades?${params}&limit=8`, mode === 'live' ? 15_000 : 0);
  return <section className={styles.dayActivity} aria-labelledby="day-activity-title">
    <div className={styles.activityHeader}><h4 id="day-activity-title">Execution activity</h4><Link href={`/trades?${params}`}>All {formatNumber(evidence.events)} events</Link></div>
    {error && <p className={styles.coverage}>Open the trade log to load activity.</p>}
    {!data && !error && <p className={styles.coverage}>Loading events…</p>}
    {data?.events.length ? <ul className={styles.events}>{data.events.map((event) => <li key={`${event.snapshot_id}-${event.type}-${event.order_id ?? event.mint}`}>
      <time dateTime={event.timestamp}>{clockFormat.format(new Date(event.timestamp))}</time>
      <strong>{event.symbol}</strong><span>{event.side ? `${event.side.toUpperCase()} · ` : ''}{EVENT_LABELS[event.type]}</span>
      <strong className={valueTone(event.pnl_usd)}>{event.pnl_usd != null ? formatPnl(event.pnl_usd) : formatPrice(event.execution_price_usd ?? event.signal_price_usd)}</strong>
    </li>)}</ul> : null}
  </section>;
}
