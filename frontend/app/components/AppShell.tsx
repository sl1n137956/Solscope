'use client';

import Link from 'next/link';
import { usePathname } from 'next/navigation';
import { useEffect, useState, type ReactNode } from 'react';
import { Activity, ChartNoAxesCombined, ClipboardList, FlaskConical, Radio, ScanLine, Workflow } from 'lucide-react';
import { apiFetch, clearSessionCache, session } from '../api-client';

const routes = [
  { path: '/', label: 'Live token feed', Icon: Radio },
  { path: '/strategies', label: 'Strategies', Icon: Workflow },
  { path: '/backtests', label: 'Backtests', Icon: ChartNoAxesCombined },
  { path: '/forward', label: 'Forward testing', Icon: Activity },
  { path: '/models', label: 'Model versions', Icon: FlaskConical },
  { path: '/trades', label: 'Trade log', Icon: ClipboardList },
];

export function AppShell({ children }: { children: ReactNode }) {
  const pathname = usePathname();
  const [canSignOut, setCanSignOut] = useState(false);
  useEffect(() => {
    let cancelled = false;
    session().then((state) => {
      if (!cancelled) setCanSignOut(state.auth_required && state.authenticated);
    }).catch(() => undefined);
    return () => { cancelled = true; };
  }, []);
  if (pathname === '/login') return <>{children}</>;

  async function signOut() {
    try {
      await apiFetch('/api/logout', { method: 'POST' });
    } finally {
      clearSessionCache();
      window.location.assign('/login');
    }
  }

  return (
    <div className="app-frame">
      <a className="skip-to-content" href="#main">Skip to content</a>
      <aside className="sidebar">
        <div className="sidebar-head">
          <Link href="/" className="brand" aria-label="Solscope home">
            <span className="brand-mark" aria-hidden="true">
              <span className="mark-corners" /><span className="mark-wave" />
            </span>
            <span className="brand-name">Solscope</span>
          </Link>
        </div>

        <nav className="sidebar-nav" aria-label="Research workspace">
          {routes.map(({ path, label, Icon }) => {
            const active = path === '/' ? pathname === path : pathname === path || pathname.startsWith(`${path}/`);
            return (
              <Link key={path} href={path} aria-current={active ? 'page' : undefined} className={`nav-link ${active ? 'nav-link-active' : ''}`}>
                <Icon size={18} strokeWidth={1.7} aria-hidden="true" className="nav-icon" />
                <span>{label}</span>
              </Link>
            );
          })}
        </nav>

        <div className="sidebar-foot">
          <div className="paper-mode">
            <span className="paper-symbol" aria-hidden="true"><ScanLine size={19} strokeWidth={1.6} /></span>
            <div><strong>Paper mode</strong><span>Simulated execution</span></div>
            <i className="paper-mode-dot" aria-hidden="true" />
          </div>
          {canSignOut && <button type="button" className="button sign-out" onClick={signOut}>Sign out</button>}
        </div>
      </aside>
      <main id="main" className="workspace">{children}</main>
    </div>
  );
}
