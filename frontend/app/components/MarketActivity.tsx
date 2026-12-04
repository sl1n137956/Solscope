import { ArrowDownLeft, ArrowUpRight, Bell, BellOff, Pause, Play, Radio, X } from 'lucide-react';
import { useEffect, useRef, useState } from 'react';
import { apiFetch } from '../api-client';
import { formatCurrency, formatPrice } from '../format';
import './market-activity.css';
import { MarketPulse } from './MarketPulse';

type Swap = {
  id: string;
  timestamp: string;
  side: 'buy' | 'sell';
  symbol: string;
  volume_usd: number | null;
  price_usd: number | null;
  pool: string;
  tx_hash: string;
};

type ActivityPayload = {
  provider: string;
  updated_at: string | null;
  stale: boolean;
  trades: Swap[];
};

const POLL_MS = 12_000;
const POPUP_DURATION_MS = 8_000;
const RECENT_MS = 120_000;
const MAX_TOASTS = 3;
const TOAST_PREF = 'solscope.swap-popups';

function ageLabel(timestamp: string, now: number) {
  const seconds = Math.max(0, Math.floor((now - Date.parse(timestamp)) / 1000));
  if (!Number.isFinite(seconds)) return '—';
  if (seconds < 5) return 'Just now';
  if (seconds < 60) return `${seconds}s ago`;
  const minutes = Math.floor(seconds / 60);
  if (minutes < 60) return `${minutes}m ago`;
  return `${Math.floor(minutes / 60)}h ago`;
}

function SwapSide({ swap }: { swap: Swap }) {
  const Icon = swap.side === 'buy' ? ArrowUpRight : ArrowDownLeft;
  return (
    <span className={`swap-side swap-${swap.side}`}>
      <Icon size={14} strokeWidth={2.25} aria-hidden="true" />
      {swap.side === 'buy' ? 'Buy' : 'Sell'}
    </span>
  );
}

export function MarketActivity() {
  const [activity, setActivity] = useState<ActivityPayload | null>(null);
  const [paused, setPaused] = useState(false);
  const [notifications, setNotifications] = useState(true);
  const [error, setError] = useState(false);
  const [flashed, setFlashed] = useState<Set<string>>(new Set());
  const [toasts, setToasts] = useState<Swap[]>([]);
  const [now, setNow] = useState(0);
  const notified = useRef(new Set<string>());
  const preference = useRef(true);
  const loaded = useRef(false);
  const timers = useRef(new Map<string, number>());

  useEffect(() => {
    try {
      preference.current = window.localStorage.getItem(TOAST_PREF) !== 'off';
      setNotifications(preference.current);
    } catch {
      // Storage may be disabled in the browser session.
    }
    const pending = timers.current;
    return () => pending.forEach(window.clearTimeout);
  }, []);

  useEffect(() => {
    if (paused) return;

    let current: AbortController | null = null;

    async function load() {
      if (current || document.visibilityState === 'hidden') return;
      const controller = new AbortController();
      current = controller;
      try {
        const response = await apiFetch('/api/market-activity', {
          cache: 'no-store',
          signal: AbortSignal.any([controller.signal, AbortSignal.timeout(10_000)]),
        });
        if (!response.ok) throw new Error('Swap source unavailable');
        const payload: ActivityPayload = await response.json();
        if (controller.signal.aborted) return;
        const loadedAt = Date.now();
        const distinct = [...new Map(payload.trades.map((swap) => [swap.id, swap])).values()];
        const arrivals = loaded.current && !payload.stale
          ? distinct.filter(({ id }) => !notified.current.has(id))
          : [];
        const visibleIds = distinct.map(({ id }) => id);
        // Preserve recent IDs across short upstream gaps without unbounded growth.
        notified.current = new Set([...visibleIds, ...notified.current].slice(0, 300));
        if (distinct.length > 0 && !payload.stale) loaded.current = true;
        setActivity({ ...payload, trades: distinct });
        setFlashed(new Set(arrivals.map(({ id }) => id)));
        setNow(loadedAt);
        setError(false);

        if (preference.current && arrivals.length > 0) {
          const shown = arrivals.filter(({ timestamp }) =>
            loadedAt - Date.parse(timestamp) <= RECENT_MS).slice(0, MAX_TOASTS);
          for (const swap of shown) {
            timers.current.set(swap.id, window.setTimeout(() => {
              timers.current.delete(swap.id);
              setToasts((active) => active.filter(({ id }) => id !== swap.id));
            }, POPUP_DURATION_MS));
          }
          setToasts((active) => [...shown, ...active].slice(0, MAX_TOASTS));
        }
      } catch {
        if (!controller.signal.aborted) setError(true);
      } finally {
        if (current === controller) current = null;
      }
    }

    void load();
    const poll = window.setInterval(() => void load(), POLL_MS);
    const clock = window.setInterval(() => setNow(Date.now()), 1_000);
    return () => {
      current?.abort();
      window.clearInterval(poll);
      window.clearInterval(clock);
    };
  }, [paused]);

  function dismissToast(id: string) {
    window.clearTimeout(timers.current.get(id));
    timers.current.delete(id);
    setToasts((active) => active.filter((swap) => swap.id !== id));
  }

  function clearToasts() {
    timers.current.forEach(window.clearTimeout);
    timers.current.clear();
    setToasts([]);
  }

  function toggleNotifications() {
    const enabled = !preference.current;
    preference.current = enabled;
    setNotifications(enabled);
    if (!enabled) clearToasts();
    try {
      window.localStorage.setItem(TOAST_PREF, enabled ? 'on' : 'off');
    } catch {
      // The preference still applies to this session with storage disabled.
    }
  }

  function togglePause() {
    if (!paused) {
      setFlashed(new Set());
      clearToasts();
    }
    setPaused(!paused);
  }

  const swaps = activity?.trades.slice(0, 12) ?? [];
  const recentlyTraded = swaps.length > 0 && now - Date.parse(swaps[0].timestamp) <= RECENT_MS;
  const delayed = Boolean(activity?.stale || error);
  const status = paused ? 'Paused' : delayed ? 'Delayed' : recentlyTraded ? 'Updating' : swaps.length ? 'Quiet' : 'Waiting';
  const statusClass = paused ? 'pill-violet' : delayed ? 'pill-warning' : recentlyTraded ? 'pill-positive' : '';

  return (
    <section className="panel market-tape" aria-labelledby="swap-tape-heading">
      <header className="market-tape-head">
        <div className="market-tape-title">
          <Radio size={17} strokeWidth={1.8} aria-hidden="true" />
          <h2 id="swap-tape-heading">Live swaps</h2>
          <span className={`pill ${statusClass}`} role="status">{status}</span>
        </div>
        <div className="market-tape-controls">
          <button className="button tape-control" type="button" onClick={togglePause} aria-pressed={paused}>
            {paused ? <Play size={13} aria-hidden="true" /> : <Pause size={13} aria-hidden="true" />}
            {paused ? 'Resume' : 'Pause tape'}
          </button>
          <button className="button tape-control" type="button" onClick={toggleNotifications} aria-pressed={notifications}>
            {notifications ? <Bell size={14} aria-hidden="true" /> : <BellOff size={14} aria-hidden="true" />}
            Popups {notifications ? 'on' : 'off'}
          </button>
        </div>
      </header>

      <MarketPulse trades={activity?.trades ?? []} />
      {swaps.length ? (
        <div className="market-tape-scroll" role="region" aria-label="Recent Solana swaps" tabIndex={0}>
          <ul className="market-tape-list">
            {swaps.map((swap) => (
              <li key={swap.id} className={`swap-card swap-card-${swap.side} ${flashed.has(swap.id) ? 'swap-card-new' : ''}`}>
                <div className="swap-card-primary">
                  <SwapSide swap={swap} />
                  {swap.tx_hash ? (
                    <a href={`https://solscan.io/tx/${encodeURIComponent(swap.tx_hash)}`} target="_blank" rel="noreferrer"
                      title={`View ${swap.symbol} transaction on Solscan`}>
                      {swap.symbol}
                    </a>
                  ) : <span>{swap.symbol}</span>}
                </div>
                <div className="swap-card-values" title={`Trade value ${formatCurrency(swap.volume_usd)} · Token price ${formatPrice(swap.price_usd)}`}>
                  <strong>{formatCurrency(swap.volume_usd)}</strong>
                  <span>{formatPrice(swap.price_usd)}</span>
                </div>
                <time dateTime={swap.timestamp} title={new Date(swap.timestamp).toLocaleString('en-US', { timeZone: 'UTC', timeZoneName: 'short' })}>
                  {ageLabel(swap.timestamp, now)}
                </time>
              </li>
            ))}
          </ul>
        </div>
      ) : (
        <p className="market-tape-empty">
          {paused ? 'Resume the tape to load observed swaps.' : error || activity?.stale
            ? 'Swap updates are delayed while the market source recovers.'
            : 'Waiting for observed swaps from tracked Solana pools.'}
        </p>
      )}

      <footer className="market-tape-foot">
        <span>{activity?.provider ?? 'GeckoTerminal'} · Sampled Solana pools</span>
        {activity?.updated_at && <time dateTime={activity.updated_at}>Source checked · {ageLabel(activity.updated_at, now)}</time>}
      </footer>

      {toasts.length > 0 && (
        <ul className="swap-toasts" aria-label="New Solana swaps">
          {toasts.map((swap) => (
            <li key={swap.id} className={`swap-toast swap-card-${swap.side}`}>
              <div role="status">
                <div className="swap-toast-main"><SwapSide swap={swap} /><strong>{swap.symbol}</strong></div>
                <p>{formatCurrency(swap.volume_usd)} swap · {formatPrice(swap.price_usd)} per token</p>
              </div>
              <button className="button button-icon" type="button" aria-label={`Dismiss ${swap.symbol} ${swap.side} popup`} onClick={() => dismissToast(swap.id)}>
                <X size={15} aria-hidden="true" />
              </button>
            </li>
          ))}
        </ul>
      )}
    </section>
  );
}
