'use client';

import { Activity, ChevronDown, Clock3, Database } from 'lucide-react';
import { useEffect, useState } from 'react';
import { apiFetch } from '../api-client';
import { formatDate, formatNumber } from '../format';
import './data-coverage.css';

interface CoveragePayload {
  mode: 'live' | 'demo';
  first_snapshot_at: string | null;
  last_snapshot_at: string | null;
  tokens: number;
  stale_tokens: number;
  missing_holder: number;
  missing_authority: number;
  missing_sellability: number;
}

const POLL_INTERVAL = 30_000;

function CoverageDate({ value }: { value: string | null | undefined }) {
  return value ? <time dateTime={value}>{formatDate(value)}</time> : '—';
}

export function DataCoverage() {
  const [coverage, setCoverage] = useState<CoveragePayload | null>(null);
  const [unavailable, setUnavailable] = useState(false);

  useEffect(() => {
    let request: AbortController | null = null;
    let stopped = false;

    async function refresh() {
      if (request || stopped || document.visibilityState === 'hidden') return;
      const controller = new AbortController();
      request = controller;
      const timeout = window.setTimeout(() => controller.abort(), 10_000);
      try {
        const response = await apiFetch('/api/data-coverage', { signal: controller.signal });
        if (!response.ok) throw new Error('Coverage is unavailable');
        const next: CoveragePayload = await response.json();
        if (!stopped) {
          setCoverage(next);
          setUnavailable(false);
        }
      } catch {
        if (!stopped) setUnavailable(true);
      } finally {
        window.clearTimeout(timeout);
        request = null;
      }
    }

    void refresh();
    const interval = window.setInterval(() => void refresh(), POLL_INTERVAL);
    return () => {
      stopped = true;
      request?.abort();
      window.clearInterval(interval);
    };
  }, []);

  const freshness = !coverage
    ? unavailable ? 'Unavailable' : 'Loading'
    : unavailable ? 'Refresh delayed'
    : coverage.mode === 'demo' ? 'Demo data'
    : !coverage.last_snapshot_at ? 'Awaiting snapshots'
    : coverage.stale_tokens > 0 ? `${formatNumber(coverage.stale_tokens)} stale`
    : 'Snapshots current';
  const freshnessClass = unavailable || (coverage?.mode === 'live' && coverage.stale_tokens > 0)
    ? 'pill-warning'
    : coverage?.mode === 'demo' ? 'pill-violet'
    : coverage?.last_snapshot_at ? 'pill-positive' : '';

  return (
    <details className="panel collection-coverage">
      <summary>
        <span className="coverage-title"><Database size={16} strokeWidth={1.7} aria-hidden="true" /> Collection coverage</span>
        <span className="coverage-summary">
          {coverage && <span className="coverage-count">{formatNumber(coverage.tokens)} tracked</span>}
          <span className={`pill ${freshnessClass}`}>
            <Activity size={12} aria-hidden="true" />
            {freshness}
          </span>
          <ChevronDown size={15} aria-hidden="true" className="coverage-chevron" />
        </span>
      </summary>
      <div className="coverage-body">
        {unavailable && <p className="coverage-status" role="status">
          {coverage ? 'Showing the last successful coverage check.' : 'Coverage refresh is unavailable. The next check runs automatically.'}
        </p>}
        <dl className="coverage-timestamps">
          <div><dt><Clock3 size={14} aria-hidden="true" /> First snapshot</dt><dd><CoverageDate value={coverage?.first_snapshot_at} /></dd></div>
          <div><dt><Clock3 size={14} aria-hidden="true" /> Latest snapshot</dt><dd><CoverageDate value={coverage?.last_snapshot_at} /></dd></div>
        </dl>
        <dl className="coverage-metrics">
          <div><dt>Stale snapshots</dt><dd>{coverage?.mode === 'demo' ? '—' : formatNumber(coverage?.stale_tokens)}</dd></div>
          <div><dt>Missing holder data</dt><dd>{formatNumber(coverage?.missing_holder)}</dd></div>
          <div><dt>Unknown authorities</dt><dd>{formatNumber(coverage?.missing_authority)}</dd></div>
          <div><dt>Unknown sellability</dt><dd>{formatNumber(coverage?.missing_sellability)}</dd></div>
        </dl>
      </div>
    </details>
  );
}
