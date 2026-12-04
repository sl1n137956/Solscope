export type Rule = {
  feature: string;
  op: ">" | ">=" | "<" | "<=" | "==";
  value: number;
};

export type Strategy = {
  id: string;
  version: string;
  name: string;
  description: string;
  entry_rules: Rule[];
  exit_rules: Rule[];
  take_profit_pct: number;
  stop_loss_pct: number;
  max_hold_minutes: number;
  initial_cash_usd: number;
  position_size_usd: number;
  max_positions: number;
  risk: { min_liquidity_usd: number; min_age_minutes: number; max_top_holder_pct: number };
  costs: {
    dex_fee_bps: number;
    base_slippage_bps: number;
    priority_fee_usd: number;
    failed_transaction_rate: number;
    fill_delay_seconds: number;
  };
};

export type Metrics = {
  total_return_pct: number;
  win_rate_pct: number;
  max_drawdown_pct: number;
  profit_factor: number | null;
  average_trade_usd: number;
  trade_count: number;
  confidence_warning: boolean;
};

export type Segment = "train" | "validation" | "test";
export type Split = {
  source: "demo" | "live";
  train_start: string;
  validation_start: string;
  test_start: string;
  end_at: string;
};
type Window = { start: string; end: string; observations: number };
export type Point = { timestamp: string; equity_usd: number };
type Outcome = { symbol: string; entry_order_id: string; pnl_usd: number };

export type Result = {
  id: number;
  source: "demo" | "live";
  strategy_id: string;
  strategy_version: string;
  segment: Segment;
  completed_at: string;
  window: Window;
};
export type ResultSummary = Result & { metrics: Metrics; without_top_3: Metrics };
export type ResultDetail = Result & {
  configuration: Omit<Strategy, "version">;
  report: {
    metrics: Metrics;
    without_top_3: Metrics;
    equity_curve: Point[];
    equity_curve_without_top_3: Point[];
    excluded_top_trades: Outcome[];
    initial_cash_usd: number;
    open_positions: number;
    pending_orders: number;
    costs: { dex_fees_usd: number; priority_fees_usd: number; slippage_usd: number; failed_transactions: number };
  };
};
export type BacktestIndex = { mode: "demo" | "live"; split: Split | null; results: ResultSummary[] };
export type StressScenario = {
  id: "baseline" | "longer-delay" | "higher-slippage" | "without-top-three";
  metrics: Metrics;
  equity_curve: Point[];
};
export type StressReport = {
  baseline_fill_delay_seconds: number;
  stressed_fill_delay_seconds: number;
  slippage_multiplier: number;
  scenarios: StressScenario[];
};

export const segments: Segment[] = ["train", "validation", "test"];
export const segmentLabels: Record<Segment, string> = { train: "Train", validation: "Validation", test: "Untouched test" };

export async function researchFetch<T>(path: string, options?: RequestInit): Promise<T> {
  const response = await apiFetch(path, options);
  if (!response.ok) {
    const data = await response.json().catch(() => null);
    throw new Error(typeof data?.detail === "string" ? data.detail : "Unable to load research data. Please try again.");
  }
  return response.json() as Promise<T>;
}

export function researchDate(value: string) {
  return new Intl.DateTimeFormat("en-US", { month: "short", day: "numeric", timeZone: "UTC" }).format(new Date(value));
}

export function dateWindow(start: string, end: string) {
  const label = researchDate(start);
  // An exclusive cutoff at midnight should display the preceding day.
  const last = researchDate(new Date(Math.max(Date.parse(start), Date.parse(end) - 1)).toISOString());
  return label === last ? label : `${label} – ${last}`;
}

const features: Record<string, [string, string]> = {
  age_minutes: ["Token age", " min"],
  price_change_5m_pct: ["5m price change", "%"],
  liquidity_usd: ["Pool liquidity", ""],
  liquidity_growth_pct: ["Liquidity growth", "%"],
  volume_1h_usd: ["1h volume", ""],
  volume_to_liquidity: ["1h volume / liquidity", "×"],
  holder_count: ["Holders", ""],
  top_holder_pct: ["Top holder concentration", "%"],
};

const utcShortTime = new Intl.DateTimeFormat("en-US", { hour: "2-digit", minute: "2-digit", hourCycle: "h23", timeZone: "UTC" });
export const researchTime = (value: number) => utcShortTime.format(value);

export function ruleDisplay(rule: Rule) {
  const [label, unit] = features[rule.feature] ?? [rule.feature, ""];
  const operator = { ">": ">", ">=": "≥", "<": "<", "<=": "≤", "==": "=" }[rule.op];
  const value = rule.feature.endsWith("_usd") ? formatCurrency(rule.value) : formatNumber(rule.value) + unit;
  return { label, threshold: `${operator} ${value}` };
}
import { apiFetch } from "./api-client";
import { formatCurrency, formatNumber } from "./format";

