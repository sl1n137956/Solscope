'use client';

import { useEffect, useState } from 'react';
import { apiFetch } from '../api-client';

export interface PaperMetrics {
  total_return_pct: number;
  win_rate_pct: number;
  max_drawdown_pct: number;
  profit_factor: number | null;
  average_trade_usd: number;
  trade_count: number;
  confidence_warning: boolean;
}

export interface PaperRun {
  run_id: string;
  strategy_id: string;
  strategy_version: string;
  strategy_name: string;
  enabled: boolean;
  started_at: string;
  latest_at: string | null;
  cash_usd: number;
  open_positions: number;
  pending_orders: number;
  metrics: PaperMetrics;
  backtest: PaperMetrics | null;
  equity_curve: { timestamp: string; equity_usd: number }[];
  activity: { signals: number; filled: number; failed: number; blocked: number; cancelled: number; outcome: number };
  warning: boolean;
  warning_reason: string | null;
}

export type Mode = 'demo' | 'live';
export const EVENT_LABELS = {
  signal: 'Signal', filled: 'Fill', outcome: 'Outcome', blocked: 'Blocked', failed: 'Failed', cancelled: 'Cancelled',
} as const;
export type EventType = keyof typeof EVENT_LABELS;

export interface TradeEvent {
  type: EventType;
  timestamp: string;
  observed_at?: string;
  snapshot_id: number;
  symbol: string;
  mint: string;
  pool: string;
  strategy_id: string;
  strategy_name: string;
  strategy_version: string;
  run_id: string;
  model_version: string | null;
  side?: 'buy' | 'sell';
  reason?: string;
  order_id?: string;
  entry_order_id?: string;
  signal_at?: string;
  signal_snapshot_id?: number;
  entry_at?: string;
  exit_at?: string;
  fill_eligible_at?: string;
  attempt?: number;
  score?: number;
  quantity?: number;
  signal_price_usd?: number;
  mid_price_usd?: number;
  execution_price_usd?: number;
  settlement_usd?: number;
  liquidity_usd?: number;
  priority_fee_usd?: number;
  dex_fee_usd?: number;
  slippage_usd?: number;
  entry_cost_usd?: number;
  exit_proceeds_usd?: number;
  pnl_usd?: number;
  return_pct?: number;
  holding_minutes?: number;
  will_retry?: boolean;
}

export async function paperRequest<T>(url: string, options: RequestInit = {}): Promise<T> {
  const response = await apiFetch(url, options);
  if (!response.ok) {
    const body: { detail?: unknown } | null = await response.json().catch(() => null);
    throw new Error(typeof body?.detail === 'string' ? body.detail : `Request failed (${response.status}).`);
  }
  return response.json() as Promise<T>;
}

export function usePaperQuery<T>(url: string, refreshMs = 0) {
  const [state, setState] = useState<{ url: string; data: T | null; error: string | null } | null>(null);
  const [revision, setRevision] = useState(0);
  useEffect(() => {
    const controller = new AbortController();
    let busy = false;
    async function load() {
      if (busy || controller.signal.aborted) return;
      busy = true;
      try {
        const data = await paperRequest<T>(url, { signal: controller.signal });
        if (!controller.signal.aborted) setState({ url, data, error: null });
      } catch (error) {
        if (!controller.signal.aborted) setState((previous) => ({
          url, data: previous?.url === url ? previous.data : null,
          error: error instanceof Error ? error.message : 'Could not load paper data.',
        }));
      } finally {
        busy = false;
      }
    }
    void load();
    const interval = refreshMs > 0 ? window.setInterval(() => {
      if (document.visibilityState === 'visible') void load();
    }, refreshMs) : null;
    return () => {
      controller.abort();
      if (interval !== null) window.clearInterval(interval);
    };
  }, [url, refreshMs, revision]);
  const current = state?.url === url ? state : null;
  return { data: current?.data ?? null, error: current?.error ?? null, refresh: () => setRevision((value) => value + 1) };
}

const signedCurrency = new Intl.NumberFormat('en-US', {
  style: 'currency', currency: 'USD', signDisplay: 'exceptZero', minimumFractionDigits: 2, maximumFractionDigits: 2,
});
const dateTime = new Intl.DateTimeFormat('en-US', {
  month: 'short', day: 'numeric', hour: 'numeric', minute: '2-digit', timeZone: 'UTC',
});

export function formatPnl(value?: number | null) {
  return value == null ? '—' : signedCurrency.format(value);
}

export function formatPaperTime(value?: string | null) {
  return value ? dateTime.format(new Date(value)) : '—';
}

export function valueTone(value?: number | null) {
  return value == null || value === 0 ? '' : value > 0 ? 'positive' : 'negative';
}
