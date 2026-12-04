# Solscope

Solscope is a Solana memecoin research and paper-trading workspace. It stores token observations, runs chronological simulations, tracks live paper execution, and records model evaluations and approvals. The application estimates trades from observed data and uses read-only public market and chain endpoints.

## Setup

Requirements are Python 3.12, Node.js 22 or newer, and Postgres 14 or newer. Docker Compose can start Postgres for local development. Redis is not used. Run these commands at the repository root.

```sh
cp .env.example .env
docker compose up -d --wait
python3 -m venv .venv
.venv/bin/python -m pip install -r backend/requirements.txt
cd backend
../.venv/bin/python -m app.cli seed
../.venv/bin/python -m app.cli serve
```

`serve` listens on `BIND_HOST` and `API_PORT` (defaults `127.0.0.1` and `8011`). A loopback bind starts without a password. Any other bind, including `0.0.0.0` or `uvicorn --host` pointed at a non-loopback address, refuses to start until both admin variables below are set. For reload during local development, `uvicorn app.main:app --host 127.0.0.1 --port 8011` is equivalent while `BIND_HOST` stays on loopback.

### Sign-in

The workspace is a single admin account. There is no external identity provider. Generate a scrypt password hash and put it in `.env`:

```sh
cd backend
../.venv/bin/python -m app.cli hash-password
```

```
ADMIN_USER=admin
ADMIN_PASSWORD_HASH=scrypt:32768:8:1:...
BIND_HOST=127.0.0.1
```

Set `BIND_HOST` to the address you actually listen on before exposing the host. The password hash uses scrypt with N=32768, r=8, p=1. Sign-in sets an HttpOnly session cookie (`solscope_session`) that lasts `SESSION_TTL_HOURS` (default 12). State-changing requests must send the matching `X-CSRF-Token` from `GET /api/session`, and the browser origin must match the request host or the forwarded host from the Next.js proxy. Failed sign-ins are limited to `LOGIN_MAX_FAILURES` per `LOGIN_WINDOW_SECONDS` for each client address (defaults 5 and 900) and the counters live in Postgres. `COOKIE_SECURE=always` when a reverse proxy terminates TLS and the app sees plain HTTP. `PUBLIC_ORIGIN` is only needed when the browser origin host is neither the API host nor `X-Forwarded-Host`. `GET /api/health` stays open. Every other API route, including model approval, rollback, and backtest runs, requires the session once credentials are set.

Next.js redirects unauthenticated page loads to `/login`. If Next.js is reached on a non-loopback host while credentials are unset, it returns 503 instead of opening the dashboard.

In another terminal, start Next.js.

```sh
cd frontend
npm ci
npm run dev -- --hostname 127.0.0.1
```

Open [localhost:3000](http://localhost:3000). The browser makes same-origin requests to Next.js, which proxies `/api` to FastAPI. Set `BACKEND_URL` before starting or building Next.js if the API uses another address. FastAPI's local OpenAPI UI is at `http://127.0.0.1:8011/docs`.

### Live collection

Set `DATA_MODE=live` in the repository `.env`, restart FastAPI, and run the collector from `backend/`.

```sh
../.venv/bin/python -m app.cli collect-once
../.venv/bin/python -m app.cli collect
```

The first command verifies a collection cycle and exits. The second polls continuously. Start the paper worker separately for automated execution. Each poll prioritizes open paper positions, recent mints, and a rotation of older mints within the public rate limits. Verified market pools stay pinned across missing data. Demo fixtures are synthetic and use an isolated data mode in API reads, backtests, paper portfolios, and model evaluation. Live backtests accumulate from the first observed snapshot. Provider history cannot reconstruct point-in-time risk fields from before collection started.

## Market data and API access

The implementation uses documented public endpoints. Official references were checked on December 3, 2026.

| Provider | Data | Access |
| --- | --- | --- |
| Jupiter Tokens v2 | First trading pool, holder count, provider-reported top-holder concentration, audit flags, and market fallbacks | Key optional. Keyless tier allows 0.5 requests per second. A free API key increases that to 1 per second. [Recent](https://developers.jup.ag/docs/api-reference/tokens/recent) · [Search](https://developers.jup.ag/docs/api-reference/tokens/search) · [Rate limits](https://developers.jup.ag/docs/portal/rate-limits.md) |
| GeckoTerminal public API v2 | Recent Solana pools, price, liquidity, volume, and observed sells | Keyless public beta with a one-minute cache and an approximate 10 requests per minute limit. [API reference](https://api.geckoterminal.com/docs/index.html) |
| Solana mainnet RPC | Batch read-only mint accounts, parsed mint and freeze authorities, and Token-2022 extensions | Keyless public RPC is rate-limited and has no production SLA. An operator can supply their own RPC endpoint if needed. [getMultipleAccounts](https://solana.com/docs/rpc/http/getmultipleaccounts) · [Public endpoints](https://solana.com/docs/references/clusters#mainnet-beta) |

No endpoint in v1 requires a paid key. DexScreener documents keyless pair data, but its Cloud requests returned HTTP 403 during validation. [DexScreener reference](https://docs.dexscreener.com/api/reference)

Launch discovery follows provider pool windows and begins when collection starts. Holder concentration uses Jupiter's provider metric and may be unavailable on very new tokens. The honeypot screen uses at least two recent observed sellers on the selected pool and known on-chain token controls. It can miss restrictions, liquidity manipulation, and malicious behavior. Missing evidence fails eligibility. Postgres keeps every discovered token, including inactive and rugged ones, plus their snapshots. A live insert also writes `snapshot_outbox` and sends `NOTIFY solscope_snapshots`. The paper worker wakes on that notification and polls every 2 seconds if it was missed. A pool is `rugged` only when this observation's reserves are exactly zero and an earlier snapshot of the same pool, already stored at decision time, had positive liquidity. A quiet pool that still has reserves stays `active`. A zero-reserve pool with no such history stays `inactive`. A missing quote stays `unknown`. The basis is stored on the snapshot provenance (`status_basis`, `prior_positive_liquidity_usd`).

## Strategy backtests

Each file in `backend/strategies/` defines a named strategy, entry rules, optional signal exits, take profit, stop loss, holding window, position size, and execution assumptions. The three examples are Launch Momentum, Liquidity Growth, and Turnover Breakout. Edit a YAML file and run a new version from the dashboard. The version hash includes the strategy's full configuration and simulator revision. The minimum safety rules are $20,000 pool liquidity, 15 minutes since the earliest observed launch, no more than 35% provider-reported top-holder concentration, a revoked mint authority, and a passing sellability screen. Strategies can tighten those thresholds.

The first backtest freezes a 60/20/20 elapsed-time split in Postgres. Train and validation can be opened repeatedly. Consuming the final test requires confirmation and one atomic claim per strategy version. Subsequent clicks read its saved result. The demo's most recent launch cohort is reserved for forward replay. Each segment starts with its own paper balance. Earlier observations can warm up indicators and never generate orders in the segment. Query partitions use the later of observation and recording time. Idle data, vanished liquidity, and positions still open at cutoff remain visible in the reported equity and execution counts.

The executor uses the first eligible later observation from the same pool and carries unmet exit orders forward. The default cost assumptions are a 60-second minimum delay, a 10 bps spread floor, a 30 bps fallback DEX fee, a $0.02 priority fee per attempted transaction, and a 3% deterministic seeded failure rate. It estimates nonlinear market impact from position size against the pool's USD liquidity using a balanced constant-product approximation. The venue fee from the observed pool takes precedence when present. Changes in routing, tick-level liquidity, fees, and execution latency can differ in real markets. Marks use estimated net liquidation value. An explicitly confirmed rug with no pool liquidity records a write-down with no synthetic sell. A missing quote can leave a position open with a conservative mark.

Results include the equity curve, net return, win rate, drawdown, profit factor, mean P&L, settled trade count, and the same metrics after removing the three largest winning trades. The second curve removes those trades' mark-to-market and settled contributions while preserving the other original fills. Any result with fewer than 100 settled trades carries a confidence warning. Profit factor is displayed as unavailable when there are no realized losses.

## Forward paper trading

Run `../.venv/bin/python -m app.cli paper` from `backend/` in live mode, alongside the collector. Each strategy version has its own simulated balance. Postgres `NOTIFY` wakes the worker. Each lane's cursor, its events, and the outbox acknowledgement commit in one transaction, so a crash does not acknowledge work that did not advance. The worker replays any missed committed snapshots from those cursors after downtime. Use `../.venv/bin/python -m app.cli replay` for the held-forward demo cohort, or start it from the Forward Tests page. Forward results compare against the same strategy version's validation run. The performance warning triggers when mean forward P&L per settled trade trails validation by more than the greater of $5 or half the magnitude of validation expectancy.

## Existing databases

Starting `serve`, `init`, `paper`, `collect`, or the API applies additive schema changes. It does not rewrite stored snapshots or drop tables.

- Trigger `snapshot_outbox_notify` on `snapshot_outbox`, which emits `NOTIFY solscope_snapshots`.
- `model_schedule.succeeded_at`, `failures`, and `next_attempt_at`. An existing `attempted_at` still waits out the retrain interval.
- `admin_sessions` and `login_attempts`.

Older `published_at` values stay as the previous handoff time. Pending outbox rows are acknowledged as the paper worker catches up. Lane cursors remain the exactly-once record, so a worker that was behind still replays committed snapshots. `REDIS_URL` is ignored if it is still in `.env`. Stop Redis after the API and the paper worker have been restarted.

Snapshots already stored as `inactive` with zero liquidity are left as recorded. The next live observation of that same pool is `rugged` when any earlier stored snapshot of the pool had positive liquidity.

## Verification

With Postgres running, use `TEST_DATABASE_URL=postgresql://solana:solana@127.0.0.1:55432/solana ../.venv/bin/python -m pytest -q` from `backend/`. Tests use isolated schemas. Run `npm run typecheck` and `npm run build` from `frontend/`.

## Adaptive model

In live mode, run `../.venv/bin/python -m app.cli model-worker` from `backend/` alongside the paper worker. Retraining defaults to every 24 hours after a successful run. A failed run retries on a 15-minute backoff that doubles up to that interval, so a failure does not consume the whole day. A killed process keeps the interval claim so two workers do not start the same run. Results are evaluated chronologically, with a separate model comparison holdout and a reserved strategy test interval. A candidate must beat the incumbent in out-of-sample simulation and in its forward shadow lane. The first model competes against the unscored strategy. Forward approval defaults to a seven-day observation period and 100 settled trades per lane. Use the Model Versions page to review each candidate, inspect its lineage, approve eligible candidates, and roll back to a prior approved release. Deployment changes the paper scoring lane. Drift alerts appear in the model dashboard.

### Operating assumptions

The demo starts from a fixed fictional archive, which gives reproducible results and an independent held-forward cohort. Live tests require enough collected history to build separate chronological segments, and live approval requires the configured forward period to elapse. This is a single-operator workspace. Bind the local app to loopback or set the admin password before listening on any other address. The database uses stock Postgres and ordinary time indexes, including on a native Windows host; Redis is not required. The asynchronous execution simulator shares cash across tokens, while pandas and VectorBT calculate portfolio performance from its actual equity series.

The classifier predicts positive net quoted return after 60 minutes, measured after delayed same-pool entry. By default it filters Launch Momentum at a 0.55 probability threshold. The final head-to-head compares net portfolio returns using the shared simulator. Paper trials use a common bounded observation window and only one challenger pair is active at a time. Drift monitoring compares recent settled approved-paper outcomes against the model's out-of-sample net expectancy. The demo's 12-hour forward replay shows the approval workflow with a pending challenger.

## Live market activity

The feed's market tape reads observed swaps from four rotating trending Solana pools. It polls GeckoTerminal's documented public trending pools and recent pool trades endpoints and shows the provider's buy/sell classification and USD amounts. It samples activity with provider caching and rate limits. The tape is read-only and works separately from the paper ledger and synthetic demo mode. Both tape endpoints are keyless as verified with live requests. [Public API reference](https://api.geckoterminal.com/docs/index.html)

## Research dashboard controls

The swaps tape has pause and popup controls. Popups show newly observed activity and can be dismissed individually. Feed coverage reports the first and most recent snapshots, stale mints, and missing risk evidence. The forward calendar groups events by UTC date for the selected strategy version and distinguishes days without fills from dates without usable quotes. Net realized P&L and marked equity remain separate. The trade ledger records fill costs and the gap between signal and fill. Stress tests re-run train or validation with five extra minutes of fill delay or with half the modeled pool depth and the spread applied twice and include the result without the three largest winners. The final holdout keeps its one-use confirmation and cannot be stress-tested.
