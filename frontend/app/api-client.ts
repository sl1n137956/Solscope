export type Session = {
  auth_required: boolean;
  authenticated: boolean;
  csrf_token: string | null;
  username: string | null;
};

let csrfToken: string | null = null;
let sessionPromise: Promise<Session> | null = null;

export function clearSessionCache() {
  csrfToken = null;
  sessionPromise = null;
}

export function session(): Promise<Session> {
  if (!sessionPromise) sessionPromise = loadSession();
  return sessionPromise;
}

async function loadSession(): Promise<Session> {
  try {
    const response = await fetch('/api/session', { cache: 'no-store' });
    if (!response.ok) throw new Error('Session unavailable.');
    const body = await response.json() as Session;
    csrfToken = body.csrf_token;
    return body;
  } catch (error) {
    sessionPromise = null;
    throw error;
  }
}

export async function apiFetch(input: string, init: RequestInit = {}): Promise<Response> {
  const headers = new Headers(init.headers);
  const method = (init.method ?? 'GET').toUpperCase();
  let state: Session | null = null;
  if (typeof window !== 'undefined') {
    state = await session();
    if (csrfToken && method !== 'GET' && method !== 'HEAD') headers.set('X-CSRF-Token', csrfToken);
  }
  const response = await fetch(input, { ...init, headers, cache: init.cache ?? 'no-store' });
  if (
    response.status === 401 && state?.auth_required && typeof window !== 'undefined'
    && !String(input).includes('/api/login') && window.location.pathname !== '/login'
  ) {
    clearSessionCache();
    window.location.assign('/login');
  }
  return response;
}
