'use client';

import Link from 'next/link';
import { Activity, CircleHelp, Layers3, Play, Radio, TriangleAlert, Wallet } from 'lucide-react';
import { useState } from 'react';
import { Area, AreaChart, CartesianGrid, ResponsiveContainer, Tooltip, XAxis, YAxis } from 'recharts';
import { formatCompact, formatCurrency, formatNumber, formatPercent } from '../format';
import { ForwardCalendar } from './ForwardCalendar';
import { formatPaperTime, formatPnl, paperRequest, usePaperQuery, valueTone, type Mode, type PaperMetrics, type PaperRun } from './paper-api';
import styles from './paper.module.css';

type ForwardData = { mode: Mode; runs: PaperRun[] };

const comparisonRows: { label: string; show: (metrics: PaperMetrics) => string; tone?: (metrics: PaperMetrics) => string }[] = [
  { label: 'Total return', show: (m) => formatPercent(m.total_return_pct, true), tone: (m) => valueTone(m.total_return_pct) },
  { label: 'Win rate', show: (m) => formatPercent(m.win_rate_pct) },
  { label: 'Max drawdown', show: (m) => formatPercent(m.max_drawdown_pct) },
  { label: 'Profit factor', show: (m) => m.profit_factor == null ? '—' : m.profit_factor.toFixed(2) },
  { label: 'Average trade', show: (m) => formatPnl(m.average_trade_usd), tone: (m) => valueTone(m.average_trade_usd) },
  { label: 'Settled trades', show: (m) => formatNumber(m.trade_count) },
];

export default function ForwardPage() {
  const { data, error, refresh } = usePaperQuery<ForwardData>('/api/forward', 15_000);
  const [runId, setRunId] = useState('');
  const [isReplaying, setIsReplaying] = useState(false);
  const [notice, setNotice] = useState<{ text: string; error?: boolean } | null>(null);
  const runs = data?.runs ?? [];
  const run = runs.find((entry) => entry.run_id === runId) ?? runs[0];

  async function replay() {
    setIsReplaying(true);
    setNotice(null);
    try {
      const result = await paperRequest<{ processed: number }>('/api/forward/replay', { method: 'POST' });
      setNotice({ text: result.processed ? 'Demo replay complete.' : 'Demo replay is up to date.' });
      refresh();
    } catch (failure) {
      setNotice({ text: failure instanceof Error ? failure.message : 'Could not replay demo.', error: true });
    } finally {
      setIsReplaying(false);
    }
  }

  return (
    <div className="page">
      <header className="page-header">
        <div>
          <h1>Forward tests</h1>
          <p>Compare paper execution with the validation backtest for each strategy version.</p>
        </div>
        {data?.mode === 'demo' && (
          <button className="button button-primary" type="button" onClick={replay} disabled={isReplaying}>
            <Play size={16} aria-hidden="true" /> {isReplaying ? 'Replaying…' : 'Replay demo'}
          </button>
        )}
      </header>

      {notice && <p className={notice.error ? 'warning-banner' : styles.notice} role="status">{notice.text}</p>}
      {error && <p className="warning-banner" role="alert">{error} <button type="button" className={styles.textButton} onClick={refresh}>Retry</button></p>}
      {!data && !error && <div className="empty-state panel" role="status">Loading paper portfolios…</div>}
      {data && !run && (
        <div className="panel empty-state">
          <Radio size={24} aria-hidden="true" />
          <h2>Waiting for paper observations</h2>
          <p>{data.mode === 'demo' ? 'Replay the reserved demo observations to populate the forward tracker.' : 'Start the paper worker and collector to begin tracking live strategies.'}</p>
        </div>
      )}

      {run && (
        <>
          <div className={styles.runBar}>
            <label className={styles.filterLabel}>Strategy version
              <span className={styles.selectWrap}>
                <select className={styles.select} value={run.run_id} onChange={(event) => setRunId(event.target.value)}>
                  {runs.map((choice) => <option value={choice.run_id} key={choice.run_id}>{choice.strategy_name}{runs.filter((candidate) => candidate.strategy_id === choice.strategy_id).length > 1 ? ` · ${choice.strategy_version.slice(0, 7)}` : ''}</option>)}
                </select>
              </span>
            </label>
            <span className={styles.observed}><Radio size={15} aria-hidden="true" /> {data?.mode === 'demo' ? 'Synthetic replay' : 'Live data · Paper fills'} <span>·</span> {run.latest_at ? `As of ${formatPaperTime(run.latest_at)} UTC` : 'Awaiting observations'}</span>
          </div>

          <div className={`metric-grid ${styles.metrics}`}>
            <Metric icon={Activity} label="Forward return" value={formatPercent(run.metrics.total_return_pct, true)} tone={valueTone(run.metrics.total_return_pct)} detail="Includes open position marks" />
            <Metric icon={Layers3} label="Settled trades" value={formatNumber(run.metrics.trade_count)} detail={`${run.activity.filled} simulated fills`} />
            <Metric icon={Radio} label="Open positions" value={formatNumber(run.open_positions)} detail={`${run.pending_orders} pending orders`} />
            <Metric icon={Wallet} label="Available paper cash" value={formatCurrency(run.cash_usd)} detail={run.enabled ? 'Portfolio enabled' : 'Portfolio archived'} />
          </div>

          {(run.warning || run.metrics.confidence_warning) && <div className={styles.alerts}>
            {run.warning && <div className="warning-banner" role="status"><TriangleAlert size={17} aria-hidden="true" /> {run.warning_reason}</div>}
            {run.metrics.confidence_warning && (
              <div className="warning-banner"><TriangleAlert size={17} aria-hidden="true" /><span><strong>Confidence warning.</strong> Only {run.metrics.trade_count} settled forward {run.metrics.trade_count === 1 ? 'trade' : 'trades'}. Use caution below 100.</span></div>
            )}
          </div>}

          <div className={styles.panels}>
            <section className={`panel ${styles.inset}`} aria-labelledby="equity-title">
              <div className={styles.panelHeading}>
                <div><h2 id="equity-title">Paper equity</h2><p>Net estimated liquidation value in USD</p></div>
              </div>
              {run.equity_curve.length > 1 ? <EquityChart run={run} /> : <div className={`empty-state ${styles.chartEmpty}`}>The equity curve appears after the first observed tick.</div>}
              <div className={styles.chartFoot}>Started {formatPaperTime(run.started_at)} UTC <Link href="/trades" className={styles.textLink}>View trade log</Link></div>
            </section>

            <section className={`panel ${styles.inset}`} aria-labelledby="comparison-title">
              <div className={styles.panelHeading}>
                <div><h2 id="comparison-title">Backtest vs. forward</h2><p>Same version, execution model, and starting balance</p></div>
              </div>
              <div className={styles.comparisonScroll}>
                <table className={styles.comparison}>
                  <thead><tr><th scope="col">Metric</th><th scope="col">Validation</th><th scope="col">Forward</th></tr></thead>
                  <tbody>{comparisonRows.map(({ label, show, tone }) => (
                    <tr key={label}>
                      <th scope="row">{label}</th>
                      <td className={run.backtest && tone ? tone(run.backtest) : ''}>{run.backtest ? show(run.backtest) : '—'}</td>
                      <td className={tone ? tone(run.metrics) : ''}>{show(run.metrics)}</td>
                    </tr>
                  ))}</tbody>
                </table>
              </div>
              {!run.backtest ? <div className={styles.comparisonNote}><CircleHelp size={15} aria-hidden="true" /> <span>Run a <Link className={styles.textLink} href="/backtests">validation backtest</Link> to populate the comparison.</span></div> : run.backtest.confidence_warning && (
                <div className={styles.comparisonNote}><TriangleAlert size={15} aria-hidden="true" /> Validation confidence warning: fewer than 100 settled trades.</div>
              )}
            </section>
          </div>
          {data && <ForwardCalendar key={run.run_id} run={run} mode={data.mode} />}
        </>
      )}
    </div>
  );
}

function Metric({ icon: Icon, label, value, detail, tone = '' }: {
  icon: typeof Activity; label: string; value: string; detail: string; tone?: string;
}) {
  return (
    <div className={`metric-card ${styles.metric}`}>
      <div className={styles.metricLabel}><Icon size={16} aria-hidden="true" /> <span>{label}</span></div>
      <strong className={`${styles.metricValue} ${tone}`}>{value}</strong>
      <span className={styles.metricDetail}>{detail}</span>
    </div>
  );
}

function EquityChart({ run }: { run: PaperRun }) {
  const curve = run.equity_curve.map(({ timestamp, equity_usd }) => ({ time: Date.parse(timestamp), equity_usd }));
  const timeFormat = new Intl.DateTimeFormat('en-US', { hour: 'numeric', minute: '2-digit', timeZone: 'UTC' });
  const dateFormat = new Intl.DateTimeFormat('en-US', { month: 'short', day: 'numeric', timeZone: 'UTC' });
  const longWindow = curve[curve.length - 1].time - curve[0].time > 24 * 60 * 60 * 1000;
  return (
    <div className={styles.chart} role="img" aria-label={`${run.strategy_name} paper equity curve`}>
      <ResponsiveContainer width="100%" height="100%" minWidth={0}>
        <AreaChart data={curve} margin={{ top: 12, right: 13, bottom: 1, left: 0 }}>
          <defs><linearGradient id="paper-equity" x1="0" y1="0" x2="0" y2="1"><stop offset="0%" stopColor="var(--accent)" stopOpacity={0.27} /><stop offset="100%" stopColor="var(--accent)" stopOpacity={0.015} /></linearGradient></defs>
          <CartesianGrid stroke="var(--border)" strokeDasharray="3 4" vertical={false} />
          <XAxis type="number" scale="time" domain={['dataMin', 'dataMax']} dataKey="time" tickFormatter={(value: number) => (longWindow ? dateFormat : timeFormat).format(new Date(value))} axisLine={false} tickLine={false} minTickGap={28} tick={{ fill: 'var(--muted)', fontSize: 12 }} />
          <YAxis domain={['auto', 'auto']} tickFormatter={(value: number) => `$${formatCompact(value)}`} axisLine={false} tickLine={false} width={64} tick={{ fill: 'var(--muted)', fontSize: 12 }} />
          <Tooltip labelFormatter={(label) => formatPaperTime(new Date(Number(label)).toISOString())} formatter={(value) => [formatCurrency(Number(value)), 'Paper equity']} contentStyle={{ background: 'var(--surface)', borderColor: 'var(--border)', borderRadius: 10 }} />
          <Area type="linear" dataKey="equity_usd" stroke="var(--accent)" strokeWidth={2} fill="url(#paper-equity)" isAnimationActive={false} activeDot={{ r: 4, fill: 'var(--accent)' }} />
        </AreaChart>
      </ResponsiveContainer>
    </div>
  );
}
