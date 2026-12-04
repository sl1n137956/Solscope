"use client";

import { Check, FlaskConical, Gauge, LockKeyhole, Play, TriangleAlert } from "lucide-react";
import { useEffect, useMemo, useState } from "react";
import { Area, CartesianGrid, ComposedChart, Line, ResponsiveContainer, Tooltip, XAxis, YAxis } from "recharts";
import { formatCurrency as money, formatNumber as number, formatPercent as percentage } from "../format";
import {
  dateWindow, researchDate, researchFetch, researchTime, segmentLabels, segments,
  type BacktestIndex, type Metrics, type Point, type ResultDetail, type Segment, type Split,
  type Strategy, type StressReport, type StressScenario,
} from "../research";

const metricLabels: [keyof Omit<Metrics, "confidence_warning">, string][] = [
  ["total_return_pct", "Total return"], ["win_rate_pct", "Win rate"], ["max_drawdown_pct", "Max drawdown"],
  ["profit_factor", "Profit factor"], ["average_trade_usd", "Average trade"], ["trade_count", "Settled trades"],
];

function metricText(metrics: Metrics, metric: (typeof metricLabels)[number][0]) {
  const value = metrics[metric];
  if (value === null) return "—";
  if (metric.endsWith("_pct")) return percentage(value, metric === "total_return_pct");
  if (metric === "average_trade_usd") return (value > 0 ? "+" : "") + money(value);
  return metric === "profit_factor" ? value.toFixed(2) : number(value);
}

function segmentWindow(split: Split | null, segment: Segment) {
  if (!split) return "Awaiting data split";
  switch (segment) {
    case "train": return dateWindow(split.train_start, split.validation_start);
    case "validation": return dateWindow(split.validation_start, split.test_start);
    case "test": return dateWindow(split.test_start, split.end_at);
  }
}

function EquityPlot({ baseline, baselineLabel, comparison, comparisonLabel, label, gradientId }: {
  baseline: Point[];
  baselineLabel: string;
  comparison?: Point[];
  comparisonLabel?: string;
  label: string;
  gradientId: string;
}) {
  const points = useMemo(() => {
    const byTime = new Map<number, { time: number; full?: number; without?: number }>();
    for (const point of baseline) {
      const time = Date.parse(point.timestamp);
      byTime.set(time, { time, full: point.equity_usd });
    }
    for (const point of comparison ?? []) {
      const time = Date.parse(point.timestamp);
      byTime.set(time, { ...byTime.get(time), time, without: point.equity_usd });
    }
    return Array.from(byTime.values()).sort((left, right) => left.time - right.time);
  }, [baseline, comparison]);
  const intraday = points.length > 1 && points[points.length - 1].time - points[0].time < 24 * 60 * 60 * 1_000;
  return (
    <>
      <div className="research-chart-plot" role="img" aria-label={label}>
        <ResponsiveContainer width="100%" height="100%" minWidth={1}>
          <ComposedChart data={points} margin={{ top: 12, right: 16, left: 0, bottom: 6 }}>
            <defs><linearGradient id={gradientId} x1="0" y1="0" x2="0" y2="1">
              <stop offset="0%" stopColor="var(--accent)" stopOpacity={0.24} />
              <stop offset="100%" stopColor="var(--accent)" stopOpacity={0.025} />
            </linearGradient></defs>
            <CartesianGrid vertical={false} stroke="var(--border)" strokeDasharray="4 4" />
            <XAxis dataKey="time" type="number" domain={["dataMin", "dataMax"]} tickCount={6} tickLine={false}
              axisLine={false} minTickGap={35} tickMargin={11} tick={{ fill: "var(--muted)", fontSize: 11 }}
              tickFormatter={(time: number) => intraday ? researchTime(time) : researchDate(new Date(time).toISOString())} />
            <YAxis width={68} tickLine={false} axisLine={false} tickMargin={9} tickCount={5}
              domain={["auto", "auto"]} tick={{ fill: "var(--muted)", fontSize: 11 }}
              tickFormatter={(value: number) => Math.abs(value) >= 1000 ? `$${(value / 1000).toFixed(1)}k` : money(value)} />
            <Tooltip contentStyle={{ backgroundColor: "var(--surface-raised)", border: "1px solid var(--border)", borderRadius: 9 }}
              labelStyle={{ color: "var(--text)", fontSize: 13 }}
              labelFormatter={(time) => typeof time === "number"
                ? `${researchDate(new Date(time).toISOString())} · ${researchTime(time)} UTC` : ""}
              formatter={(value, name) => [typeof value === "number" ? money(value) : value, name]} />
            <Area type="linear" dataKey="full" name={baselineLabel} stroke="var(--accent)" strokeWidth={2.2}
              fill={`url(#${gradientId})`} connectNulls dot={false} isAnimationActive={false} />
            {comparison && <Line type="linear" dataKey="without" name={comparisonLabel} stroke="var(--violet)"
              strokeWidth={1.6} strokeDasharray="5 5" connectNulls dot={false} isAnimationActive={false} />}
          </ComposedChart>
        </ResponsiveContainer>
      </div>
      <div className="research-legend">
        <span><i />{baselineLabel}</span>
        {comparison && <span><i className="alternate" />{comparisonLabel}</span>}
      </div>
    </>
  );
}

function EquityChart({ result }: { result: ResultDetail }) {
  const [showExclusion, setShowExclusion] = useState(true);
  return (
    <section className="panel research-chart">
      <header className="research-panel-header">
        <div><h3>Equity curve</h3><p className="muted">Marked portfolio value in USD after estimated costs.</p></div>
        <label className="research-toggle">
          <input type="checkbox" checked={showExclusion} onChange={(event) => setShowExclusion(event.target.checked)} />
          <span>Show without top 3</span>
        </label>
      </header>
      <EquityPlot baseline={result.report.equity_curve} baselineLabel="All trades"
        comparison={showExclusion ? result.report.equity_curve_without_top_3 : undefined} comparisonLabel="Without top 3"
        label={`Portfolio equity from ${money(result.report.initial_cash_usd)} starting cash across the ${segmentLabels[result.segment]} period`}
        gradientId="full-equity-fill" />
    </section>
  );
}

const scenarioNames: Record<StressScenario["id"], string> = {
  baseline: "Baseline", "longer-delay": "Longer delay", "higher-slippage": "Higher slippage",
  "without-top-three": "Without top 3",
};

function StressTests({ result }: { result: ResultDetail }) {
  const [data, setData] = useState<StressReport | null>(null);
  const [running, setRunning] = useState(false);
  const [issue, setIssue] = useState("");
  const [scenarioId, setScenarioId] = useState<StressScenario["id"]>("longer-delay");
  const baseline = data?.scenarios.find((row) => row.id === "baseline");
  const active = data?.scenarios.find((row) => row.id === scenarioId);

  async function run() {
    setIssue("");
    setRunning(true);
    try {
      setData(await researchFetch<StressReport>(`/api/backtests/${result.id}/stress`, { method: "POST" }));
    } catch (error) {
      setIssue(error instanceof Error ? error.message : "Unable to run stress tests.");
    } finally {
      setRunning(false);
    }
  }

  return (
    <section className="panel research-stress">
      <header className="research-panel-header">
        <div><h3>Stress tests</h3>
          <p className="muted">{result.segment === "test"
            ? "Stress tests are reserved for train and validation to keep the final evaluation single-use."
            : "Compare the saved baseline with slower fills, higher slippage, and the removal of its top three winners."}</p>
        </div>
        {result.segment !== "test" && !data && <button className="button" disabled={running} onClick={run}>
          <Gauge size={16} aria-hidden /> {running ? "Running stress tests…" : "Run stress tests"}
        </button>}
      </header>
      {issue && <p className="research-error" role="alert">{issue}</p>}
      {data && baseline && active && <>
        <div className="research-stress-controls" role="group" aria-label="Compare equity with">
          {data.scenarios.filter((row) => row.id !== "baseline").map((row) => <button type="button" className="button"
            key={row.id} aria-pressed={row.id === scenarioId} onClick={() => setScenarioId(row.id)}>{scenarioNames[row.id]}</button>)}
        </div>
        <EquityPlot baseline={baseline.equity_curve} baselineLabel="Baseline" comparison={active.equity_curve}
          comparisonLabel={scenarioNames[active.id]} label={`Baseline equity compared with ${scenarioNames[active.id]}`}
          gradientId="stress-equity-fill" />
        <div className="table-scroll"><table className="research-table">
          <thead><tr><th scope="col">Scenario</th>{metricLabels.map(([key, label]) => <th scope="col" key={key}>{label}</th>)}</tr></thead>
          <tbody>{data.scenarios.map(({ id, metrics }) => <tr key={id} data-selected={id === scenarioId}>
            <th scope="row">{scenarioNames[id]}</th>
            {metricLabels.map(([key]) => <td key={key}>{metricText(metrics, key)}
              {key === "trade_count" && metrics.confidence_warning && <>
                {" "}<TriangleAlert size={13} className="research-warning-icon" aria-label="Confidence warning" />
              </>}
            </td>)}
          </tr>)}</tbody>
        </table></div>
        {data.scenarios.some((row) => row.metrics.confidence_warning) && <p className="research-stress-note">
          <TriangleAlert size={14} aria-hidden /> Confidence warning for scenarios with fewer than 100 settled trades.
        </p>}
        <p className="muted research-stress-note">
          Longer delay adds {data.stressed_fill_delay_seconds - data.baseline_fill_delay_seconds}s to the {data.baseline_fill_delay_seconds}s
          minimum fill delay. Higher slippage uses {number(100 / data.slippage_multiplier)}% of the execution depth and applies the
          spread factor {data.slippage_multiplier}×. Both scenarios replay the same observations and safety rules.
        </p>
      </>}
    </section>
  );
}

function BacktestReport({ result }: { result: ResultDetail }) {
  const { report } = result;
  const warning = report.metrics.confidence_warning || report.without_top_3.confidence_warning;
  const returnClass = report.metrics.total_return_pct >= 0 ? "positive" : "negative";
  return (
    <section className="research-report" aria-label="Backtest report">
      <header className="research-results-heading">
        <div><h2>{result.configuration.name}</h2><p className="muted">
          {dateWindow(result.window.start, result.window.end)} UTC · {number(result.window.observations)} observations
        </p></div>
        <div className="research-result-badges">
          <span className="research-version">{result.source === "demo" ? "Synthetic demo" : "Live-collected paper data"}</span>
          <span className="research-version">{segmentLabels[result.segment]}</span>
        </div>
      </header>
      {warning && <div className="warning-banner research-warning" role="status">
        <TriangleAlert size={17} aria-hidden />
        <div><strong>Confidence warning</strong>
          <span>{report.metrics.confidence_warning
            ? `This run settled ${report.metrics.trade_count} trades. Results with fewer than 100 trades are sensitive to individual outcomes.`
            : `Removing the top three winners leaves ${report.without_top_3.trade_count} trades, below the 100-trade threshold.`}</span>
        </div>
      </div>}
      <div className="research-metrics">
        {metricLabels.map(([key, label]) => (
          <div className="metric-card research-metric" key={key}>
            <span>{label}</span><strong className={key === "total_return_pct" ? returnClass : ""}>{metricText(report.metrics, key)}</strong>
          </div>
        ))}
      </div>
      <EquityChart key={result.id} result={result} />
      <div className="research-report-details">
        <section className="panel research-comparison">
          <header className="research-panel-header"><div>
            <h3>Impact of the top 3 winners</h3>
            <p className="muted">Original fills with the largest positive trade contributions removed.</p>
          </div></header>
          <div className="table-scroll"><table className="research-table">
            <thead><tr><th scope="col">Metric</th><th scope="col">All trades</th><th scope="col">Without top 3</th></tr></thead>
            <tbody>{metricLabels.map(([key, label]) => (
              <tr key={key}><th scope="row">{label}</th><td>{metricText(report.metrics, key)}</td>
                <td>{metricText(report.without_top_3, key)}</td></tr>
            ))}</tbody>
          </table></div>
          {report.excluded_top_trades.length > 0 && <div className="research-excluded">
            <span className="muted">Excluded trades</span>
            {report.excluded_top_trades.map((trade) => <span className="research-version" key={trade.entry_order_id}>
              {trade.symbol} <b className="positive">+{money(trade.pnl_usd)}</b>
            </span>)}
          </div>}
        </section>
        <section className="panel research-costs">
          <header className="research-panel-header"><div><h3>Execution costs</h3><p className="muted">Costs and unsettled exposure at cutoff.</p></div></header>
          <dl>
            <div><dt>DEX fees</dt><dd>{money(report.costs.dex_fees_usd)}</dd></div>
            <div><dt>Priority fees</dt><dd>{money(report.costs.priority_fees_usd)}</dd></div>
            <div><dt>Estimated slippage</dt><dd>{money(report.costs.slippage_usd)}</dd></div>
            <div><dt>Failed transactions</dt><dd>{number(report.costs.failed_transactions)}</dd></div>
            <div><dt>Open positions</dt><dd>{number(report.open_positions)}</dd></div>
            <div><dt>Pending orders</dt><dd>{number(report.pending_orders)}</dd></div>
          </dl>
        </section>
      </div>
      <StressTests key={result.id} result={result} />
    </section>
  );
}

export function BacktestWorkspace({ requestedStrategy }: { requestedStrategy?: string }) {
  const [strategies, setStrategies] = useState<Strategy[]>([]);
  const [index, setIndex] = useState<BacktestIndex | null>(null);
  const [strategyId, setStrategyId] = useState("");
  const [segment, setSegment] = useState<Segment>("validation");
  const [historyId, setHistoryId] = useState<number | null>(null);
  const [result, setResult] = useState<ResultDetail | null>(null);
  const [issue, setIssue] = useState("");
  const [detailIssue, setDetailIssue] = useState("");
  const [loading, setLoading] = useState(true);
  const [running, setRunning] = useState(false);
  const [confirmTest, setConfirmTest] = useState(false);

  useEffect(() => {
    const controller = new AbortController();
    Promise.all([
      researchFetch<{ strategies: Strategy[] }>("/api/strategies", { signal: controller.signal }),
      researchFetch<BacktestIndex>("/api/backtests", { signal: controller.signal }),
    ]).then(([available, data]) => {
      setStrategies(available.strategies);
      setIndex(data);
      setStrategyId(available.strategies.find((strategy) => strategy.id === requestedStrategy)?.id
        ?? available.strategies[0]?.id ?? "");
    }).catch((err: Error) => { if (!controller.signal.aborted) setIssue(err.message); })
      .finally(() => { if (!controller.signal.aborted) setLoading(false); });
    return () => controller.abort();
  }, [requestedStrategy]);

  const active = strategies.find((strategy) => strategy.id === strategyId);
  const saved = index?.results.find((row) => row.strategy_id === strategyId && row.strategy_version === active?.version
    && row.segment === segment);
  const resultId = historyId ?? saved?.id;

  useEffect(() => {
    if (!resultId) return;
    const controller = new AbortController();
    researchFetch<ResultDetail>(`/api/backtests/${resultId}`, { signal: controller.signal })
      .then(setResult)
      .catch((err: Error) => { if (!controller.signal.aborted) setDetailIssue(err.message); });
    return () => controller.abort();
  }, [resultId]);

  function resetSelection() {
    setHistoryId(null);
    setConfirmTest(false);
    setIssue("");
    setDetailIssue("");
  }

  async function runBacktest() {
    if (!active || running) return;
    if (segment === "test" && !confirmTest) {
      setConfirmTest(true);
      return;
    }
    setRunning(true);
    resetSelection();
    try {
      const response = await researchFetch<ResultDetail>("/api/backtests", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ strategy_id: active.id, segment, confirm_test: confirmTest }),
      });
      setResult(response);
      setHistoryId(response.id);
      setIndex(await researchFetch<BacktestIndex>("/api/backtests"));
    } catch (error) {
      setIssue(error instanceof Error ? error.message : "Unable to run the backtest.");
      // A separate request may have already consumed a version's test. Refresh its saved status.
      const current = await researchFetch<BacktestIndex>("/api/backtests").catch(() => null);
      if (current) setIndex(current);
    } finally {
      setRunning(false);
    }
  }

  return (
    <div className="page research-page">
      <div className="page-header"><div>
        <h1>Backtest results</h1>
        <p>Test paper strategies against chronological, point-in-time observations.</p>
      </div>{index && <span className="pill">{index.mode === "demo" ? "Synthetic demo" : "Live-collected paper data"}</span>}</div>
      <section className="panel research-run-panel" aria-label="Configure backtest">
        <div className="research-run-controls">
          <label><span>Strategy version</span>
            <select value={strategyId} disabled={loading || running || !strategies.length} onChange={(event) => {
              setStrategyId(event.target.value);
              resetSelection();
            }}>
              {!strategies.length && <option value="">{loading ? "Loading strategies…" : "No strategy available"}</option>}
              {strategies.map((strategy) => <option key={strategy.id} value={strategy.id}>
                {strategy.name} · v{strategy.version.slice(0, 7)}
              </option>)}
            </select>
          </label>
          <div className="research-period">
            <span>Time split</span>
            <div className="research-segments" role="group" aria-label="Time segment">
              {segments.map((option) => <button type="button" key={option}
                disabled={running} aria-pressed={option === segment} onClick={() => { setSegment(option); resetSelection(); }}>
                {option === "test" && <LockKeyhole size={13} aria-hidden />}
                <span>{segmentLabels[option]}</span>
              </button>)}
            </div>
          </div>
          <button className={saved ? "button" : "button button-primary"} type="button"
            disabled={loading || running || !active || Boolean(saved) || confirmTest} onClick={runBacktest}>
            {saved ? <Check size={16} aria-hidden /> : <Play size={15} aria-hidden />}
            {running ? "Running…" : saved ? "Result saved" : segment === "test" ? "Review test run" : "Run backtest"}
          </button>
        </div>
        <div className="research-split">
          {segments.map((option) => <div key={option} data-selected={option === segment}>
            <span>{segmentLabels[option]}</span><strong>{segmentWindow(index?.split ?? null, option)}</strong>
          </div>)}
        </div>
        {confirmTest && <div className="warning-banner research-warning research-confirm" role="alert">
          <LockKeyhole size={17} aria-hidden />
          <div><strong>Use the untouched test?</strong><span>This strategy version gets one evaluation on this period. Its result is saved for future review.</span></div>
          <button className="button" onClick={() => setConfirmTest(false)}>Cancel</button>
          <button className="button button-primary" onClick={runBacktest}>Use untouched test</button>
        </div>}
        {segment === "test" && !confirmTest && <p className="muted research-test-note">
          {saved ? "The test for this strategy version has been used. Its saved result is shown below."
            : "The untouched test is available once per strategy version."}
        </p>}
        {issue && <p className="research-error" role="alert">{issue}</p>}
      </section>
      {result?.id === resultId && result ? <BacktestReport result={result} />
        : detailIssue ? <div className="panel empty-state" role="alert">{detailIssue}</div>
          : <div className="panel empty-state research-empty" role="status">
            <span className="research-icon"><FlaskConical size={20} aria-hidden /></span>
            <h2>{loading || running || resultId ? "Loading backtest results…" : "No result for this selection"}</h2>
            {!loading && !running && !resultId && <p className="muted">Run a backtest to review equity, costs, and individual trade impact.</p>}
          </div>}
      {index && index.results.length > 0 && <section className="panel research-history">
        <header className="research-panel-header"><div><h3>Saved results</h3></div></header>
        <div className="table-scroll"><table className="research-table">
          <thead><tr><th scope="col">Strategy</th><th scope="col">Segment</th><th scope="col">Period</th>
            <th scope="col">Return</th><th scope="col">Trades</th><th scope="col" aria-label="Action" /></tr></thead>
          <tbody>{index.results.map((row) => (
            <tr key={row.id} data-selected={row.id === resultId}>
              <th scope="row">{strategies.find((strategy) => strategy.id === row.strategy_id)?.name ?? row.strategy_id}
                <code>v{row.strategy_version.slice(0, 7)}</code></th>
              <td>{segmentLabels[row.segment]}</td>
              <td>{dateWindow(row.window.start, row.window.end)}</td>
              <td className={row.metrics.total_return_pct >= 0 ? "positive" : "negative"}>{metricText(row.metrics, "total_return_pct")}</td>
              <td>{number(row.metrics.trade_count)} {row.metrics.confidence_warning && (
                <TriangleAlert size={13} className="research-warning-icon" aria-label="Confidence warning" />
              )}</td>
              <td><button type="button" disabled={running || row.id === resultId} className="button"
                onClick={() => {
                  resetSelection();
                  setStrategyId(row.strategy_id);
                  setSegment(row.segment);
                  setHistoryId(row.id);
                }}>
                {row.id === resultId ? "Viewing" : "View"}
              </button></td>
            </tr>
          ))}</tbody>
        </table></div>
      </section>}
    </div>
  );
}
