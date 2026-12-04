const plain = new Intl.NumberFormat('en-US');
const compact = new Intl.NumberFormat('en-US', { notation: 'compact', maximumFractionDigits: 2 });
const dollars = new Intl.NumberFormat('en-US', { style: 'currency', currency: 'USD', maximumFractionDigits: 2 });
const times = new Intl.DateTimeFormat('en-US', { dateStyle: 'medium', timeStyle: 'short', timeZone: 'UTC' });

type Numeric = number | null | undefined;

function known(value: Numeric): value is number {
  return typeof value === 'number' && Number.isFinite(value);
}

export function formatNumber(value: Numeric) {
  return known(value) ? plain.format(value) : '—';
}

export function formatCompact(value: Numeric) {
  return known(value) ? compact.format(value) : '—';
}

export function formatCurrency(value: Numeric) {
  return known(value) ? dollars.format(value) : '—';
}

export function formatPercent(value: Numeric, signed = false) {
  if (!known(value)) return '—';
  return `${signed && value > 0 ? '+' : ''}${value.toFixed(2)}%`;
}

export function formatDate(value: string | null | undefined) {
  if (!value) return '—';
  const date = new Date(value);
  return Number.isNaN(date.getTime()) ? '—' : `${times.format(date)} UTC`;
}

export function formatPrice(value: Numeric) {
  if (!known(value)) return '—';
  if (value === 0 || Math.abs(value) >= 1) return dollars.format(value);
  const magnitude = Math.abs(value);
  return magnitude < 1e-8
    ? `$${value.toExponential(2)}`
    : `$${value.toFixed(Math.max(4, 3 - Math.floor(Math.log10(magnitude)))).replace(/0+$/, '')}`;
}
