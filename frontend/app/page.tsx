import { TokenFeed } from './components/TokenFeed';
import type { FeedPayload } from './feed-types';

export const dynamic = 'force-dynamic';

export default async function FeedPage() {
  let initial: FeedPayload | null = null;
  try {
    const backend = process.env.BACKEND_URL ?? 'http://127.0.0.1:8011';
    const response = await fetch(new URL('/api/tokens', backend), {
      cache: 'no-store',
      signal: AbortSignal.timeout(4_000),
    });
    if (response.ok) initial = await response.json();
  } catch {
    // A client retry can recover if the collector or backend is still starting.
  }
  return <TokenFeed initial={initial} />;
}
