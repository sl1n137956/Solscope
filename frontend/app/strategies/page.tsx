"use client";

import { Activity, BarChart3, FlaskConical, ShieldCheck, Waves } from "lucide-react";
import Link from "next/link";
import { useEffect, useState } from "react";
import { formatCurrency } from "../format";
import { researchFetch, ruleDisplay, type Rule, type Strategy } from "../research";
import "../research.css";

const icons = { "launch-momentum": Activity, "liquidity-growth": Waves, "turnover-breakout": BarChart3 };

function RuleList({ rules }: { rules: Rule[] }) {
  return (
    <ul className="research-rules">
      {rules.map((rule, index) => {
        const { label, threshold } = ruleDisplay(rule);
        return <li key={index}><span>{label}</span><code>{threshold}</code></li>;
      })}
    </ul>
  );
}

function StrategyCard({ strategy }: { strategy: Strategy }) {
  const Icon = icons[strategy.id as keyof typeof icons] ?? FlaskConical;
  return (
    <article className="panel research-strategy-card">
      <div className="research-card-top">
        <span className="research-icon" data-strategy={strategy.id}><Icon size={20} aria-hidden /></span>
        <span className="research-version" title={strategy.version}>v{strategy.version.slice(0, 7)}</span>
      </div>
      <h2>{strategy.name}</h2>
      <p className="muted research-strategy-description">{strategy.description}</p>
      <dl className="research-strategy-stats">
        <div><dt>Position size</dt><dd>{formatCurrency(strategy.position_size_usd)}</dd></div>
        <div><dt>Max hold</dt><dd>{strategy.max_hold_minutes}m</dd></div>
        <div><dt>Open limit</dt><dd>{strategy.max_positions}</dd></div>
      </dl>
      <div className="research-rule-group">
        <h3>Entry rules <small>All required</small></h3>
        <RuleList rules={strategy.entry_rules} />
      </div>
      <div className="research-rule-group">
        <h3>Exit rules <small>Any trigger</small></h3>
        <ul className="research-rules">
          <li><span>Take profit</span><code className="positive">+{strategy.take_profit_pct}%</code></li>
          <li><span>Stop loss</span><code className="negative">−{strategy.stop_loss_pct}%</code></li>
        </ul>
        <RuleList rules={strategy.exit_rules} />
      </div>
      <div className="research-card-footer">
        <Link className="button" href={`/backtests?strategy=${encodeURIComponent(strategy.id)}`}>
          <FlaskConical size={15} aria-hidden /> Backtest
        </Link>
      </div>
    </article>
  );
}

export default function StrategiesPage() {
  const [strategies, setStrategies] = useState<Strategy[]>([]);
  const [error, setError] = useState("");
  const [loading, setLoading] = useState(true);
  const [attempt, setAttempt] = useState(0);

  useEffect(() => {
    const controller = new AbortController();
    researchFetch<{ strategies: Strategy[] }>("/api/strategies", { signal: controller.signal })
      .then((data) => setStrategies(data.strategies))
      .catch((err: Error) => { if (!controller.signal.aborted) setError(err.message); })
      .finally(() => { if (!controller.signal.aborted) setLoading(false); });
    return () => controller.abort();
  }, [attempt]);

  return (
    <div className="page research-page">
      <div className="page-header">
        <div><h1>Strategies</h1><p>Review paper strategy rules and edit their YAML files in <code>backend/strategies</code>.</p></div>
      </div>
      {error ? (
        <div className="panel empty-state" role="alert">
          <p>{error}</p>
          <button className="button" onClick={() => { setError(""); setLoading(true); setAttempt(attempt + 1); }}>Retry</button>
        </div>
      ) : loading ? <div className="panel empty-state" role="status">Loading strategies…</div>
        : strategies.length ? (
          <div className="research-strategy-grid">{strategies.map((s) => <StrategyCard strategy={s} key={s.id} />)}</div>
        ) : <div className="panel empty-state">Add a YAML configuration in <code>backend/strategies</code> to get started.</div>}
      <section className="panel research-safety">
        <header><span className="research-icon"><ShieldCheck size={18} aria-hidden /></span><div>
          <h2>Required safety filters</h2><p className="muted">Every entry must pass these checks both at signal time and before the simulated fill.</p>
        </div></header>
        <dl>
          <div><dt>Pool liquidity</dt><dd>≥ $20,000</dd></div>
          <div><dt>Token age</dt><dd>≥ 15 min</dd></div>
          <div><dt>Holder concentration</dt><dd>≤ 35%</dd></div>
          <div><dt>Mint authority</dt><dd>Revoked</dd></div>
          <div><dt>Sellability screen</dt><dd>Pass required</dd></div>
        </dl>
        <p className="muted">Strategies can tighten these limits. Unavailable safety evidence blocks new entries.</p>
      </section>
    </div>
  );
}
