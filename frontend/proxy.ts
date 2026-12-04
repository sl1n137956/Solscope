import { NextResponse } from 'next/server';
import type { NextRequest } from 'next/server';

type Session = { auth_required?: boolean; authenticated?: boolean };

function loopback(hostname: string) {
  const host = hostname.replace(/^\[|\]$/g, '').split('%')[0];
  return host === 'localhost' || host === '127.0.0.1' || host === '::1';
}

async function readSession(request: NextRequest): Promise<Session | null> {
  const backend = process.env.BACKEND_URL ?? 'http://127.0.0.1:8011';
  const headers = new Headers();
  const cookie = request.headers.get('cookie');
  if (cookie) headers.set('cookie', cookie);
  try {
    const response = await fetch(new URL('/api/session', backend), { headers, cache: 'no-store' });
    if (!response.ok) return null;
    return await response.json() as Session;
  } catch {
    return null;
  }
}

function continueRequest(request: NextRequest) {
  const headers = new Headers(request.headers);
  headers.set('x-forwarded-host', request.headers.get('host') ?? request.nextUrl.host);
  headers.set('x-forwarded-proto', request.nextUrl.protocol.replace(':', ''));
  return NextResponse.next({ request: { headers } });
}

export async function proxy(request: NextRequest) {
  const { pathname } = request.nextUrl;
  if (pathname === '/api/health') return continueRequest(request);
  const state = await readSession(request);
  if (!state) {
    if (pathname === '/login') return continueRequest(request);
    if (pathname.startsWith('/api')) {
      return new NextResponse('Solscope API is unavailable.', { status: 503 });
    }
    return NextResponse.redirect(new URL('/login', request.url));
  }
  if (!state.auth_required && !loopback(request.nextUrl.hostname)) {
    return new NextResponse(
      'Solscope refuses to serve this host without ADMIN_USER and ADMIN_PASSWORD_HASH.',
      { status: 503 },
    );
  }
  if (pathname.startsWith('/api') || pathname === '/login') return continueRequest(request);
  if (state.auth_required && !state.authenticated) {
    return NextResponse.redirect(new URL('/login', request.url));
  }
  return continueRequest(request);
}

export const config = {
  matcher: ['/((?!_next/static|_next/image|favicon.ico|.*\\..*).*)'],
};
