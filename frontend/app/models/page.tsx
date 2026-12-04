"use client";

import { useCallback, useEffect, useState } from "react";
import { BrainCircuit, CircleAlert, FlaskConical, History, ShieldCheck } from "lucide-react";
import { apiFetch } from "../api-client";
import { formatCurrency, formatNumber, formatPercent } from "../format";
import { ApprovalTimeline, PendingApprovalTimeline, ResultMode, type ApprovalRequirements, type Evidence, type Mode, type PaperEvidence } from "./approval-timeline";

type Version = {
  id: string; created_at: string; state: string; can_approve: boolean; threshold: number;
  baseline_id: string | null; policy: {strategy_name: string}; dataset: {
    sha256: string; training_samples: number; holdout_samples: number; label: string;
  }; walk_forward: {fold: number; start_at: string; end_at: string; samples: number; training_samples: number; auc: number | null}[];
  out_of_sample: Evidence; forward: PaperEvidence | null;
};
type Registry = {mode: Mode; champion_id: string | null; rollback_id: string | null; versions: Version[];
  approval_requirements?: ApprovalRequirements;
  alerts: {message: string; created_at: string; sample_trades: number; confidence_warning: boolean;
    expected_average_trade_usd: number; observed_average_trade_usd: number}[];
  deployment_history: {id: number; action: string; version_id: string; created_at: string}[]};

const date = (s?: string) => s ? new Date(s).toLocaleDateString(undefined,{month:"short",day:"numeric",year:"numeric"}) : "—";
const states: Record<string,string> = {champion:"Champion", paper_trial:"Paper trial", approval_ready:"Ready for approval", oos_failed:"Holdout failed", paper_failed:"Paper trial failed", superseded:"Superseded", queued:"Queued"};

function Comparison({title, value, mode}: {title:string; value:Evidence | null; mode:Mode}) {
  return <section className="panel model-comparison">
    <div className="model-result-heading"><h2>{title}</h2><ResultMode mode={mode}/></div>
    {value ? <>
      <p className="muted">{date(value.start_at ?? value.started_at)} – {date(value.end_at)}</p>
      <div className="model-score-pair">{(["challenger","incumbent"] as const).map(side => {
        const result = value[side];
        return <div key={side}><span className="muted">{side === "challenger" ? "Challenger" : "Incumbent"}</span>
        <strong className={result ? result.total_return_pct >= 0 ? "positive" : "negative" : undefined}>{formatPercent(result?.total_return_pct, true)}</strong>
        <span className="muted">{result ? `${formatNumber(result.trade_count)} settled trades` : "Awaiting observations"}</span></div>;
      })}</div>
      {(value.challenger?.confidence_warning || value.incumbent?.confidence_warning) && <p className="warning-banner"><CircleAlert size={15}/> Confidence warning · fewer than 100 trades</p>}
      <p className="muted">{value.passed ? "Outperformance gate passed." : value.reason ?? "Outperformance gate failed."}</p>
    </> : <p className="muted">A successful out-of-sample comparison opens a paper trial.</p>}
  </section>;
}

export default function Models() {
  const [data, setData] = useState<Registry | null>(null);
  const [selected, setSelected] = useState("");
  const [error, setError] = useState("");
  const [busy, setBusy] = useState("");
  const refresh = useCallback(async () => {
    const reply = await apiFetch("/api/models");
    if (!reply.ok) throw new Error("The model registry is unavailable.");
    setData(await reply.json());
  }, []);
  useEffect(() => {
    refresh().catch(e => setError(e.message));
    const timer = setInterval(() => refresh().catch(e => setError(e.message)), 30_000);
    return () => clearInterval(timer);
  }, [refresh]);
  const version = data?.versions.find(v => v.id === selected) ?? data?.versions[0];
  const previouslyApproved = Boolean(data?.deployment_history.some(entry => entry.action === "approve" && entry.version_id === version?.id));
  async function action(name: string, id?: string) {
    setBusy(name); setError("");
    try {
      const reply = await apiFetch("/api/models/" + name, {
        method:"POST", headers:{"Content-Type":"application/json"}, body:JSON.stringify({version_id:id}),
      });
      const result = await reply.json();
      if (!reply.ok) throw new Error(typeof result.detail === "string" ? result.detail : "The model action failed.");
      if (name === "train" && result.id) setSelected(result.id);
      await refresh();
    } catch (e) {setError(e instanceof Error ? e.message : "The model action failed.");}
    finally {setBusy("");}
  }
  return <div className="page model-page">
    <header className="page-header"><div><h1>Model versions</h1><p className="muted">Walk-forward evidence and manual approval for LightGBM paper scoring.</p></div>
      <button className="button button-primary" disabled={!!busy} onClick={() => action("train")}><FlaskConical size={16}/>{busy === "train" ? "Training model…" : "Train challenger"}</button>
    </header>
    {error && <p className="warning-banner" role="alert"><CircleAlert size={16}/>{error}</p>}
    <div className="model-grid">
      <section className="panel model-summary"><ShieldCheck size={20}/><div><h2>Active champion</h2><strong>{data?.champion_id ?? "No approved model"}</strong></div>
        {data?.rollback_id && <button className="button" disabled={!!busy} onClick={() => action("rollback",data.rollback_id!)}><History size={15}/> Roll back</button>}
      </section>
      <section className="panel model-summary"><BrainCircuit size={20}/><div><h2>Drift alerts</h2><strong>{data?.alerts.length ? data.alerts.length + " recorded" : "None recorded"}</strong></div></section>
    </div>
    {!!data?.alerts.length && <section className="panel model-comparison" aria-labelledby="drift-details">
      <div className="model-result-heading"><h2 id="drift-details">Drift alert details</h2><ResultMode mode={data.mode}/></div>
      {data.alerts.map(a => <div key={a.created_at}>
        <p>{a.message} · {date(a.created_at)}</p>
        <p className="muted">{formatCurrency(a.observed_average_trade_usd)} average over {formatNumber(a.sample_trades)} settled trades · {formatCurrency(a.expected_average_trade_usd)} historical average</p>
        {a.confidence_warning && <p className="warning-banner"><CircleAlert size={15} aria-hidden="true"/> Confidence warning · fewer than 100 trades</p>}
      </div>)}
    </section>}
    <section className="panel">
      <div className="model-section"><h2>Version history</h2><span className="muted">{data?.versions.length ?? 0} versions</span></div>
      <div className="table-scroll"><table className="data-table"><thead><tr><th>Version</th><th>Status</th><th>Training labels</th><th>Holdout labels</th><th>Created</th></tr></thead><tbody>
        {data?.versions.map(v => <tr key={v.id}><td><button className={"button model-version " + (version?.id === v.id ? "model-selected" : "")} onClick={() => setSelected(v.id)}>{v.id}</button></td><td><span className="pill">{states[v.state] ?? v.state}</span></td><td>{v.dataset.training_samples.toLocaleString()}</td><td>{v.dataset.holdout_samples.toLocaleString()}</td><td>{date(v.created_at)}</td></tr>)}
      </tbody></table></div>
      {!data?.versions.length && <p className="empty-state">{data ? "Train a challenger once enough observations have been collected." : "Loading model registry…"}</p>}
    </section>
    {data?.approval_requirements && !version && <PendingApprovalTimeline mode={data.mode} requirements={data.approval_requirements}/>}
    {data && version && <>
      <div className="model-section model-detail"><div><h2>Evaluation details</h2><p className="muted">{version.policy.strategy_name} · {(version.threshold * 100).toFixed(0)}% score threshold · {version.baseline_id ?? "Unscored baseline"}</p></div>
        <div className="model-actions"><a className="button" href={"/api/models/" + version.id + "/dataset"} download={"solscope-model-"+version.id+".json"}>Dataset lineage</a>
        {!previouslyApproved && <button className="button button-primary" disabled={Boolean(busy) || !version.can_approve} onClick={() => action("approve",version.id)}>Approve for paper trading</button>}</div>
      </div>
      <ApprovalTimeline version={version} mode={data.mode} previouslyApproved={previouslyApproved}/>
      <div className="model-grid"><Comparison title="Out-of-sample backtest" value={version.out_of_sample} mode={data.mode}/><Comparison title="Forward paper trial" value={version.forward} mode={data.mode}/></div>
      <section className="panel"><div className="model-section model-result-heading"><h2>Walk-forward folds</h2><ResultMode mode={data.mode}/></div>
        <div className="table-scroll"><table className="data-table"><thead><tr><th>Fold</th><th>Validation window</th><th>Training labels</th><th>Validation labels</th><th>ROC AUC</th></tr></thead><tbody>
          {version.walk_forward.map(f => <tr key={f.fold}><td>{f.fold}</td><td>{date(f.start_at)} – {date(f.end_at)}</td><td>{f.training_samples.toLocaleString()}</td><td>{f.samples.toLocaleString()}</td><td>{f.auc?.toFixed(3) ?? "—"}</td></tr>)}
        </tbody></table></div>
        <p className="muted model-label">{version.dataset.label}</p>
      </section>
    </>}
    {!!data?.deployment_history.length && <section className="panel model-comparison"><h2>Approval and rollback history</h2>{data.deployment_history.map(d => <p key={d.id}>{date(d.created_at)} · {d.action} · {d.version_id}</p>)}</section>}
    <style jsx global>{`
      .model-page h2{font-size:16px;margin:0;font-weight:620}.model-page .panel{margin-bottom:18px}
      .model-grid{display:grid;grid-template-columns:repeat(2,minmax(0,1fr));gap:16px}
      .model-summary{padding:20px;display:flex;align-items:center;gap:14px;min-height:94px}
      .model-summary :global(svg){color:var(--accent);flex-shrink:0}.model-summary h2{color:var(--muted);font-size:13px;margin-bottom:4px}
      .model-summary strong{font-size:17px}.model-summary button{margin-left:auto}
      .model-section{padding:18px 20px;display:flex;align-items:center;justify-content:space-between;gap:12px}
      .model-detail{padding-inline:0}.model-actions{display:flex;flex-wrap:wrap;gap:8px}
      .model-result-heading{display:flex;align-items:center;justify-content:space-between;flex-wrap:wrap;gap:8px}
      .model-comparison{padding:20px}.model-comparison p{margin:10px 0 0}.model-score-pair{margin:15px 0;display:grid;grid-template-columns:repeat(2,minmax(0,1fr));gap:12px}
      .model-score-pair>div{padding:12px;border:1px solid var(--border);border-radius:8px;display:grid;gap:4px}
      .model-score-pair strong{font-family:var(--font-mono);font-size:24px}.model-score-pair span{font-size:13px}
      .model-version{font-family:var(--font-mono)}.model-selected{color:var(--accent)}
      .model-label{padding:12px 20px;margin:0}.model-page .warning-banner{display:flex;align-items:center;gap:8px}
      @media(max-width:660px){.model-grid{grid-template-columns:1fr;gap:0}.model-detail{align-items:flex-start;flex-direction:column}}
    `}</style>
  </div>;
}
