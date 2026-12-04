import { useId, useState } from 'react';
import { Activity } from 'lucide-react';
import { formatCompact, formatCurrency, formatPrice } from '../format';

type Print = {id:string; pool:string; symbol:string; timestamp:string; side:'buy'|'sell'; price_usd:number|null; volume_usd:number|null};

function MovingNumber({value}: {value:string}) {
  return <span className="pulse-number" aria-label={value}>{Array.from(value).map((digit,index) =>
    <span aria-hidden="true" key={index}><span key={digit}>{digit}</span></span>
  )}</span>;
}

export function MarketPulse({trades}: {trades:Print[]}) {
  const [selected,setSelected] = useState('');
  const gradient = useId();
  const pools = [...new Map(trades.filter(t => t.price_usd !== null).map(t => [t.pool,t.symbol])).entries()];
  const pool = pools.some(([id]) => id === selected) ? selected : pools[0]?.[0];
  const prints = trades.filter(t => t.pool === pool && t.price_usd !== null)
    .sort((a,b) => Date.parse(a.timestamp) - Date.parse(b.timestamp));
  const latest = prints.at(-1);
  const first = prints[0];
  if (!latest || !first) return null;
  const prices = prints.map(p => p.price_usd!);
  const min = Math.min(...prices), max = Math.max(...prices);
  const change = first.price_usd! > 0 ? (latest.price_usd! / first.price_usd! - 1)*100 : 0;
  const positive = change >= 0;
  const points = prices.map((price,i) => [12 + i * 576/Math.max(prices.length-1,1), max === min ? 76 : 132 - (price-min)*110/(max-min)]);
  const line = points.map(([x,y],i) => (i ? 'L' : 'M') + x + ',' + y).join(' ');
  const [lastX,lastY] = points.at(-1)!;
  const buy = prints.filter(row=>row.side==='buy').length;
  const volume = prints.reduce((sum,p)=>sum+(p.volume_usd ?? 0),0);
  return <div className={`market-pulse ${positive ? 'pulse-rise' : 'pulse-fall'}`}>
    <div className="pulse-main">
      <div className="pulse-kicker"><Activity size={15} aria-hidden="true"/> Observed swap price</div>
      {pools.length > 1 ? <select aria-label="Selected market pool" value={pool} onChange={e=>setSelected(e.target.value)}>
        {pools.map(([id,symbol])=><option key={id} value={id}>{symbol} · {id.slice(0,5)}</option>)}
      </select> : <div className="pulse-symbol">{latest.symbol}</div>}
      <strong className="pulse-price"><MovingNumber value={formatPrice(latest.price_usd)}/></strong>
      <div className="pulse-change"><MovingNumber value={`${positive ? '+' : ''}${change.toFixed(2)}%`}/> <span>across sampled swaps</span></div>
    </div>
    <div className="pulse-chart">
      {points.length > 1 ? <svg viewBox="0 0 600 150" preserveAspectRatio="none" role="img" aria-label={`Observed swap prices for ${latest.symbol}, ${prices.length} samples`}>
        <defs><linearGradient id={gradient} x2="0" y2="100%"><stop stopColor="currentColor" stopOpacity=".28"/><stop offset="1" stopColor="currentColor" stopOpacity="0"/></linearGradient></defs>
        {[24,60,96,132].map(y=><line key={y} x1="0" x2="600" y1={y} y2={y} className="pulse-gridline"/>)}
        <path d={`${line} L${lastX},150 L12,150 Z`} fill={`url(#${gradient})`}/>
        <path d={line} fill="none" stroke="currentColor" strokeWidth="2" vectorEffect="non-scaling-stroke"/>
        <circle cx={lastX} cy={lastY} r="8" fill="currentColor" opacity=".25"/><circle cx={lastX} cy={lastY} r="3" fill="currentColor"/>
      </svg> : <p>Waiting for another swap at this pool.</p>}
      <div className="pulse-stats" aria-label="Sampled swaps breakdown">
        <span>Buys <strong><MovingNumber value={formatCompact(buy)}/></strong></span>
        <span>Sells <strong><MovingNumber value={formatCompact(prints.length-buy)}/></strong></span>
        <span>Sampled volume <strong><MovingNumber value={formatCurrency(volume)}/></strong></span>
      </div>
    </div>
  </div>;
}
