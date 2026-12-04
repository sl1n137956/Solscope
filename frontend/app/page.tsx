import { cookies } from 'next/headers';
import { TokenFeed } from './components/TokenFeed';
import type { FeedPayload } from './feed-types';

export const dynamic = 'force-dynamic';

export default async function FeedPage() {
  let initial: FeedPayload | null = null;
  try {
    const backend = process.env.BACKEND_URL ?? 'http://127.0.0.1:8011';
    const jar = await cookies();
    const cookie = jar.getAll().map(({ name, value }) => `${name}=${value}`).join('; ');
    const response = await fetch(new URL('/api/tokens', backend), {
      cache: 'no-store',
      headers: cookie ? { cookie } : undefined,
      signal: AbortSignal.timeout(4_000),
    });
    if (response.ok) initial = await response.json();
  } catch {
    // A client retry can recover if the collector or backend is still starting.
  }
  return <TokenFeed initial={initial} />;
}
