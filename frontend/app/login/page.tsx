'use client';

import { FormEvent, useEffect, useState } from 'react';
import { apiFetch, session } from '../api-client';

export default function LoginPage() {
  const [username, setUsername] = useState('');
  const [password, setPassword] = useState('');
  const [error, setError] = useState('');
  const [busy, setBusy] = useState(false);
  const [ready, setReady] = useState(false);

  useEffect(() => {
    let cancelled = false;
    session().then((state) => {
      if (cancelled) return;
      if (!state.auth_required || state.authenticated) {
        window.location.replace('/');
        return;
      }
      setReady(true);
    }).catch(() => {
      if (!cancelled) setError('The research API is unavailable.');
    });
    return () => { cancelled = true; };
  }, []);

  async function submit(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    setBusy(true);
    setError('');
    try {
      const response = await apiFetch('/api/login', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ username, password }),
      });
      const body = await response.json().catch(() => null);
      if (!response.ok) {
        setError(typeof body?.detail === 'string' ? body.detail : 'Sign-in failed.');
        return;
      }
      window.location.assign('/');
    } catch {
      setError('Sign-in failed.');
    } finally {
      setBusy(false);
    }
  }

  return (
    <div className="login-screen">
      <form className="login-card panel" onSubmit={submit}>
        <div className="brand">
          <span className="brand-mark" aria-hidden="true"><span className="mark-corners" /><span className="mark-wave" /></span>
          <span className="brand-name">Solscope</span>
        </div>
        <div>
          <h1>Sign in</h1>
          <p className="muted">Paper research workspace. No wallet is connected.</p>
        </div>
        {error && <p className="warning-banner" role="alert">{error}</p>}
        <label>
          Username
          <input name="username" autoComplete="username" value={username} onChange={(event) => setUsername(event.target.value)} required />
        </label>
        <label>
          Password
          <input name="password" type="password" autoComplete="current-password" value={password} onChange={(event) => setPassword(event.target.value)} required />
        </label>
        <button className="button button-primary" type="submit" disabled={!ready || busy}>
          {busy ? 'Signing in…' : 'Sign in'}
        </button>
      </form>
    </div>
  );
}
