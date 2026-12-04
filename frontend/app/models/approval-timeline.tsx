import { BadgeCheck, CircleX, Clock3, LockKeyhole } from "lucide-react";
import type { ReactNode } from "react";
import { formatDate, formatNumber } from "../format";
import styles from "./timeline.module.css";

export type Mode = "demo" | "live";
type Result = { total_return_pct: number; trade_count: number; confidence_warning: boolean };
export type Evidence = {
  challenger: Result | null;
  incumbent: Result | null;
  passed: boolean;
  reason?: string | null;
  start_at?: string;
  started_at?: string;
  end_at?: string;
};
export type PaperEvidence = Evidence & {
  complete: boolean;
  days_required: number;
  trades_required: number;
  remaining_seconds?: number;
};
export type ApprovalRequirements = { evaluation_window_days: number; trades_per_portfolio: number };

type VersionApproval = {
  state: string;
  can_approve: boolean;
  out_of_sample: Evidence;
  forward: PaperEvidence | null;
};

type GateState = "passed" | "waiting" | "failed" | "locked";
const icons = { passed: BadgeCheck, waiting: Clock3, failed: CircleX, locked: LockKeyhole };
const secondsPerDay = 24 * 60 * 60;
const durationUnits = [
  [secondsPerDay, "day"], [60 * 60, "hour"], [60, "minute"],
] as const;

export function ResultMode({ mode }: { mode: Mode }) {
  return <span className={`pill ${mode === "demo" ? "pill-violet" : "pill-positive"}`}>
    {mode === "demo" ? "DEMO · Synthetic data" : "LIVE · Observed data"}
  </span>;
}

function timeLeft(seconds: number): string {
  if (seconds === 0) return "Window elapsed";
  if (seconds < 60) return "Less than a minute left";
  let remaining = seconds;
  const parts = [];
  for (const [length, unit] of durationUnits) {
    const count = Math.floor(remaining / length);
    if (count) parts.push(`${count} ${unit}${count === 1 ? "" : "s"}`);
    remaining %= length;
  }
  return `${parts.slice(0, 2).join(" ")} left`;
}

function Timeline({ mode, children }: { mode: Mode; children: ReactNode }) {
  return <section className={`panel ${styles.timeline}`} aria-labelledby="approval-timeline-title">
    <div className={styles.heading}><h2 id="approval-timeline-title">Approval timeline</h2><ResultMode mode={mode} /></div>
    <ol className={styles.steps}>{children}</ol>
  </section>;
}

function Gate({ title, label, state, children }: { title: string; label: string; state: GateState; children: ReactNode }) {
  const Icon = icons[state];
  return <li className={styles.step} data-state={state}>
    <span className={styles.stepIcon}><Icon size={17} aria-hidden="true" /></span>
    <div className={styles.stepContent}>
      <div className={styles.stepHeading}><h3>{title}</h3><span>{label}</span></div>
      {children}
    </div>
  </li>;
}

function Progress({ name, value, max, label }: { name: string; value: number; max: number; label: string }) {
  return <div className={styles.progressRow}>
    <div className={styles.progressLabel}><span>{name}</span><strong>{label}</strong></div>
    <progress aria-label={name} aria-valuetext={label} value={Math.min(value, max)} max={max} />
  </div>;
}

function TrialProgress({ trial, mode }: { trial: PaperEvidence; mode: Mode }) {
  const totalTime = trial.days_required * secondsPerDay;
  const remaining = trial.remaining_seconds ?? (trial.complete ? 0 : null);
  return <div className={styles.trialProgress}>
    {remaining != null && totalTime > 0 && <Progress name={`${trial.days_required}-day paper window`}
      value={Math.max(0, totalTime - remaining)} max={totalTime} label={timeLeft(remaining)} />}
    {(["challenger", "incumbent"] as const).map(side => {
      const count = trial[side]?.trade_count ?? 0;
      const needed = Math.max(0, trial.trades_required - count);
      return <Progress key={side} name={`${side === "challenger" ? "Challenger" : "Incumbent"} trades`}
        value={count} max={trial.trades_required} label={needed ? `${formatNumber(needed)} ${trial.complete ? "short" : "left"}` : "Target met"} />;
    })}
    <p className={styles.trialNote}>
      {formatNumber(trial.trades_required)} settled trades required per portfolio. {mode === "demo"
        ? "Demo time advances with synthetic observations."
        : trial.end_at ? `Window closes ${formatDate(trial.end_at)}.` : ""}
    </p>
  </div>;
}

export function PendingApprovalTimeline({ mode, requirements }: { mode: Mode; requirements: ApprovalRequirements }) {
  const days = requirements.evaluation_window_days;
  const trades = requirements.trades_per_portfolio;
  return <Timeline mode={mode}>
    <Gate title="Historical holdout" label="Awaiting challenger" state="waiting">
      <p>Train a challenger after collecting enough complete same-pool outcomes.</p>
    </Gate>
    <Gate title="Forward paper trial" label="Waiting" state="locked">
      <p>After a holdout win, the challenger and incumbent run paper portfolios for {formatNumber(days)} {days === 1 ? "day" : "days"}. Each needs {formatNumber(trades)} settled {trades === 1 ? "trade" : "trades"}.</p>
    </Gate>
    <Gate title="Manual approval" label="Blocked" state="locked">
      <p>Approval opens after the challenger beats the incumbent in both comparisons.</p>
    </Gate>
  </Timeline>;
}

export function ApprovalTimeline({ version, mode, previouslyApproved }: {
  version: VersionApproval;
  mode: Mode;
  previouslyApproved: boolean;
}) {
  const oosPassed = version.out_of_sample.passed;
  const trial = version.forward;
  const paperPassed = Boolean(trial?.passed);
  const paperFailed = Boolean(trial?.complete && !paperPassed);
  const obsolete = version.state === "superseded" && !previouslyApproved;
  const paperState = obsolete ? "locked" : paperPassed ? "passed" : paperFailed ? "failed" : trial ? "waiting" : "locked";
  const paperLabel = obsolete ? "Archived" : { passed: "Passed", failed: "Failed", waiting: "In progress", locked: "Waiting" }[paperState];
  const paperBlocker = !oosPassed ? "A paper trial requires an out-of-sample win."
    : obsolete ? "This trial was evaluated against a previous incumbent."
    : trial?.reason ?? (trial ? "Both portfolios completed the trial and the challenger earned a higher net return."
      : "A paper trial opens when the current challenger’s slot becomes available.");
  const approval = previouslyApproved || version.state === "champion"
    ? { state: "passed" as const, label: "Approved", text: "This model received manual approval for paper scoring." }
    : version.can_approve
      ? { state: "waiting" as const, label: "Ready for review", text: "Both performance gates passed. Approve to activate paper scoring." }
      : { state: "locked" as const, label: "Blocked", text: !oosPassed ? "The challenger must beat the incumbent in the historical holdout."
        : obsolete ? "The incumbent changed. A fresh comparison is required."
        : paperFailed ? "The paper trial ended without a qualifying win."
        : "Approval opens after the paper window closes, both portfolios meet the trade target, and the challenger earns a higher net return." };

  return <Timeline mode={mode}>
      <Gate title="Historical holdout" label={oosPassed ? "Passed" : "Failed"} state={oosPassed ? "passed" : "failed"}>
        <p>{oosPassed ? "Challenger earned a higher net return on unseen observations." : "There is no qualifying net return win on unseen observations."}</p>
      </Gate>
      <Gate title="Forward paper trial" label={paperLabel} state={paperState}>
        <p>{paperBlocker}</p>
        {trial && <TrialProgress trial={trial} mode={mode} />}
      </Gate>
      <Gate title="Manual approval" label={approval.label} state={approval.state}><p>{approval.text}</p></Gate>
  </Timeline>;
}
