export interface TokenSnapshot {
  id: number;
  source: 'live' | 'demo';
  mint: string;
  symbol: string;
  name: string;
  pool: string | null;
  observed_at: string;
  recorded_at: string | null;
  available_at: string;
  first_pool_at: string | null;
  price_usd: number | null;
  liquidity_usd: number | null;
  volume_24h_usd: number | null;
  volume_1h_usd: number | null;
  price_change_5m_pct: number | null;
  holder_count: number | null;
  top_holder_pct: number | null;
  mint_authority_revoked: boolean | null;
  freeze_authority_revoked: boolean | null;
  honeypot: 'pass' | 'fail' | 'unknown';
  status: 'active' | 'inactive' | 'rugged' | 'unknown';
  venue: string | null;
  market_url: string | null;
  sell_count_5m: number | null;
  passes_safety: boolean;
  is_stale: boolean;
  model_score?: number | null;
}

export interface FeedPayload {
  mode: 'demo' | 'live';
  updated_at: string | null;
  summary: {
    tracked: number;
    qualified: number;
    median_liquidity: number | null;
    launches_24h: number;
  };
  tokens: TokenSnapshot[];
}
