import type { Metadata } from 'next';
import type { ReactNode } from 'react';
import { GeistSans } from 'geist/font/sans';
import { GeistMono } from 'geist/font/mono';
import { AppShell } from './components/AppShell';
import './globals.css';

export const metadata: Metadata = {
  title: { default: 'Solscope · Solana Research', template: '%s · Solscope' },
  description: 'Point-in-time Solana memecoin research and paper trading.',
};

export default function RootLayout({ children }: { children: ReactNode }) {
  return (
    <html lang="en" className={`${GeistSans.variable} ${GeistMono.variable}`}>
      <body><AppShell>{children}</AppShell></body>
    </html>
  );
}
