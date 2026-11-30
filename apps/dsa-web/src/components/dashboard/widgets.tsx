import type { ReactNode } from 'react';
import { Link } from 'react-router-dom';
import {
  Activity,
  ArrowUpRight,
  BarChart3,
  Flame,
  Gauge,
  Layers,
  Settings2,
  Target,
  TrendingDown,
  TrendingUp,
  Zap,
} from 'lucide-react';
import { cn } from '../../utils/cn';
import type {
  DashboardOverview,
  DashboardSectorItem,
  DashboardStockRow,
} from '../../api/dashboard';

/* ------------------------------------------------------------------ 格式化 */

export function num(value: number | null | undefined): number | null {
  return typeof value === 'number' && Number.isFinite(value) ? value : null;
}

export function fmtPrice(value: number | null | undefined, digits = 2): string {
  const v = num(value);
  return v == null ? '—' : v.toFixed(digits);
}

/** 个股/板块涨跌幅：入参为小数（0.0123），输出 +1.23% */
export function fmtStockPct(value: number | null | undefined): string {
  const v = num(value);
  if (v == null) return '—';
  return `${v >= 0 ? '+' : ''}${(v * 100).toFixed(2)}%`;
}

/** 指数涨跌幅：入参已是百分数 */
export function fmtIndexPct(value: number | null | undefined): string {
  const v = num(value);
  if (v == null) return '—';
  return `${v >= 0 ? '+' : ''}${v.toFixed(2)}%`;
}

/** A 股语义：红涨绿跌 */
export function pctClass(value: number | null | undefined): string {
  const v = num(value);
  if (v == null || v === 0) return 'text-muted-text';
  return v > 0 ? 'text-danger' : 'text-success';
}

export function fmtBigNum(value: number | null | undefined, unit = ''): string {
  const v = num(value);
  if (v == null) return '—';
  const sign = v < 0 ? '-' : '';
  const abs = Math.abs(v);
  if (abs >= 1e12) return `${sign}${(abs / 1e12).toFixed(2)}万亿${unit}`;
  if (abs >= 1e8) return `${sign}${(abs / 1e8).toFixed(2)}亿${unit}`;
  if (abs >= 1e4) return `${sign}${(abs / 1e4).toFixed(0)}万${unit}`;
  return `${v.toFixed(0)}${unit}`;
}

export function scoreColor(value: number): string {
  if (value >= 70) return 'text-danger';
  if (value >= 55) return 'text-orange-400';
  if (value >= 45) return 'text-amber-400';
  if (value >= 30) return 'text-lime-400';
  return 'text-success';
}

export function boardTag(symbol: string): { label: string; tone: string } | null {
  if (/^(300|301|302)/.test(symbol)) return { label: '创', tone: 'text-orange-400 border-orange-400/30 bg-orange-400/10' };
  if (/^688/.test(symbol)) return { label: '科', tone: 'text-cyan-400 border-cyan-400/30 bg-cyan-400/10' };
  if (symbol.endsWith('.BJ')) return { label: '北', tone: 'text-fuchsia-400 border-fuchsia-400/30 bg-fuchsia-400/10' };
  return null;
}

/* ------------------------------------------------------------------ 骨架 */

export function SectionTitle({
  icon: Icon,
  title,
  hint,
  action,
  onConfig,
  configTitle,
}: {
  icon: typeof Activity;
  title: string;
  hint?: ReactNode;
  action?: { to: string; label: string };
  onConfig?: () => void;
  configTitle?: string;
}) {
  return (
    <div className="mb-2 flex shrink-0 items-center justify-between gap-2">
      <div className="flex min-w-0 items-center gap-1.5">
        <span className="h-3 w-0.5 shrink-0 rounded-full bg-gradient-to-b from-cyan to-cyan/30" />
        <Icon className="h-3.5 w-3.5 shrink-0 text-cyan" />
        <h2 className="truncate text-xs font-semibold text-foreground" title={title}>{title}</h2>
      </div>
      <div className="flex min-w-0 items-center gap-1.5">
        {hint ? <span className="min-w-0 truncate font-mono text-[10px] text-muted-text">{hint}</span> : null}
        {action ? (
          <Link
            to={action.to}
            className="inline-flex min-h-6 shrink-0 items-center gap-0.5 whitespace-nowrap rounded px-1 text-[10px] text-secondary-text hover:bg-elevated hover:text-cyan"
          >
            {action.label}
            <ArrowUpRight className="h-3 w-3 shrink-0" aria-hidden="true" />
          </Link>
        ) : null}
        {onConfig ? (
          <button
            type="button"
            onClick={onConfig}
            title={configTitle ?? '配置计算方式'}
            aria-label={configTitle ?? '配置计算方式'}
            className="rounded p-0.5 text-muted-text transition-colors hover:bg-elevated hover:text-cyan"
          >
            <Settings2 className="h-3.5 w-3.5" />
          </button>
        ) : null}
      </div>
    </div>
  );
}

export function MiniMetric({ label, value, cls = 'text-foreground' }: { label: string; value: string; cls?: string }) {
  return (
    <div className="rounded-md border border-border/40 bg-subtle-soft px-2 py-1.5">
      <div className="text-[10px] text-muted-text">{label}</div>
      <div className={cn('mt-0.5 font-mono text-xs font-semibold tabular-nums', cls)}>{value}</div>
    </div>
  );
}

export function KpiCell({
  label,
  value,
  sub,
  tone = 'neutral',
}: {
  label: ReactNode;
  value: ReactNode;
  sub?: ReactNode;
  tone?: 'bull' | 'bear' | 'accent' | 'neutral';
}) {
  const isPlain = typeof value === 'string' || typeof value === 'number';
  const color =
    tone === 'bull' ? 'text-danger' : tone === 'bear' ? 'text-success' : tone === 'accent' ? 'text-cyan' : 'text-foreground';
  return (
    <div className="min-w-0 overflow-hidden rounded-lg border border-border bg-elevated/60 px-2 py-1.5 shadow-[0_1px_2px_hsl(var(--border)/0.4)]">
      <div className="flex items-center gap-1 text-[11px] text-muted-text">{label}</div>
      <div className={cn('mt-1 truncate font-mono text-lg font-semibold leading-none tabular-nums', isPlain ? color : 'text-foreground')}>
        {value}
      </div>
      {sub ? <div className="mt-1 truncate text-[10px] text-muted-text">{sub}</div> : null}
    </div>
  );
}

function StockName({ row }: { row: DashboardStockRow }) {
  const tag = boardTag(row.symbol);
  return (
    <Link
      to={`/?stock=${encodeURIComponent(row.symbol.split('.')[0])}`}
      className="flex min-w-0 items-center gap-1 text-left hover:text-cyan"
      title={`${row.name} ${row.symbol}`}
    >
      {tag ? (
        <span className={cn('shrink-0 rounded border px-0.5 text-[9px] leading-4', tag.tone)}>{tag.label}</span>
      ) : null}
      <span className="min-w-0 truncate">{row.name}</span>
    </Link>
  );
}

/* ------------------------------------------------------------------ 指数播报 */

export function IndexTicker({ data }: { data: DashboardOverview }) {
  const items = data.indices ?? [];
  return (
    <div className="flex h-full flex-col">
      <SectionTitle icon={Gauge} title="核心指数" hint={`${data.quoteStatus.source} · ${data.quoteStatus.running ? '盘中' : '收盘'}`} />
      <div className="grid min-h-0 flex-1 grid-cols-2 gap-1.5 sm:grid-cols-3">
        {items.map((item) => (
          <div key={item.symbol} className="flex items-center justify-between gap-2 rounded-md border border-border/40 bg-subtle-soft px-2 py-1">
            <span className="min-w-0 truncate text-[11px] text-muted-text">{item.name}</span>
            <span className="flex shrink-0 items-baseline gap-1.5 font-mono text-xs tabular-nums">
              <span className={pctClass(item.changePct)}>{fmtPrice(item.lastPrice)}</span>
              <span className={cn('text-[10px]', pctClass(item.changePct))}>{fmtIndexPct(item.changePct)}</span>
            </span>
          </div>
        ))}
      </div>
    </div>
  );
}

/* ------------------------------------------------------------------ 涨跌广度 */

export function BreadthWidget({ data }: { data: DashboardOverview }) {
  const b = data.breadth;
  const upWidth = b.total ? (b.up / b.total) * 100 : 0;
  const flatWidth = b.total ? (b.flat / b.total) * 100 : 0;
  return (
    <div className="flex h-full flex-col">
      <SectionTitle icon={BarChart3} title="涨跌广度" hint={`${b.total} 只`} />
      <div className="flex items-baseline gap-2 font-mono tabular-nums">
        <span className="text-2xl font-semibold text-danger">{b.up}</span>
        <span className="text-[10px] text-danger/80">涨 {b.upPct.toFixed(1)}%</span>
        <span className="ml-auto text-lg font-semibold text-success">{b.down}</span>
        <span className="text-[10px] text-success/80">跌</span>
        <span className="text-sm text-muted-text">{b.flat}平</span>
      </div>
      <div className="mt-2 flex h-1.5 overflow-hidden rounded-full bg-border/40">
        <div style={{ width: `${upWidth}%` }} className="bg-danger/80" />
        <div style={{ width: `${flatWidth}%` }} className="bg-muted-text/50" />
        <div style={{ width: `${100 - upWidth - flatWidth}%` }} className="bg-success/80" />
      </div>
      <div className="mt-2 grid grid-cols-2 gap-1.5">
        <MiniMetric label="平均涨跌" value={fmtStockPct(b.avgPct)} cls={pctClass(b.avgPct)} />
        <MiniMetric label="中位涨跌" value={fmtStockPct(b.medianPct)} cls={pctClass(b.medianPct)} />
        <MiniMetric label="强涨(≥3%)" value={`${b.strongUp} 只`} cls="text-danger" />
        <MiniMetric label="强跌(≤-3%)" value={`${b.strongDown} 只`} cls="text-success" />
      </div>
    </div>
  );
}

/* ------------------------------------------------------------------ 情绪雷达 */

function polar(cx: number, cy: number, r: number, index: number, total: number) {
  const angle = (Math.PI * 2 * index) / total - Math.PI / 2;
  return { x: cx + r * Math.cos(angle), y: cy + r * Math.sin(angle) };
}

export function EmotionRadarWidget({ data }: { data: DashboardOverview }) {
  const points = data.radar ?? [];
  const size = 132;
  const center = size / 2;
  const radius = 46;
  const total = Math.max(points.length, 3);
  const path = points
    .map((p, i) => {
      const { x, y } = polar(center, center, (radius * Math.max(0, Math.min(100, p.value))) / 100, i, total);
      return `${x.toFixed(1)},${y.toFixed(1)}`;
    })
    .join(' ');
  const rings = [0.25, 0.5, 0.75, 1];

  return (
    <div className="flex h-full flex-col">
      <SectionTitle icon={Target} title="情绪雷达" hint={`${data.emotion.score} 分 · ${data.emotion.label}`} />
      <div className="flex min-h-0 flex-1 items-center gap-2">
        <svg viewBox={`0 0 ${size} ${size}`} className="h-[132px] w-[132px] shrink-0">
          {rings.map((ratio) => (
            <polygon
              key={ratio}
              className="stroke-border"
              fill="none"
              strokeWidth={0.6}
              points={Array.from({ length: total })
                .map((_, i) => {
                  const { x, y } = polar(center, center, radius * ratio, i, total);
                  return `${x},${y}`;
                })
                .join(' ')}
            />
          ))}
          {points.map((p, i) => {
            const { x, y } = polar(center, center, radius, i, total);
            return <line key={p.key} x1={center} y1={center} x2={x} y2={y} className="stroke-border" strokeWidth={0.6} />;
          })}
          <polygon points={path} className="fill-cyan/25 stroke-cyan" strokeWidth={1.4} />
          {points.map((p, i) => {
            const { x, y } = polar(center, center, (radius * Math.max(0, Math.min(100, p.value))) / 100, i, total);
            return <circle key={p.key} cx={x} cy={y} r={2} className="fill-cyan" />;
          })}
          {points.map((p, i) => {
            const { x, y } = polar(center, center, radius + 12, i, total);
            return (
              <text
                key={p.key}
                x={x}
                y={y}
                textAnchor="middle"
                dominantBaseline="middle"
                className="fill-current text-[8px] text-muted-text"
              >
                {p.label}
              </text>
            );
          })}
        </svg>
        <div className="min-w-0 flex-1 space-y-1">
          {data.emotion.dimensions.map((dim) => (
            <div key={dim.key} className="flex items-center gap-1.5 text-[10px]">
              <span className="w-7 shrink-0 text-muted-text">{dim.label}</span>
              <div className="h-1 flex-1 overflow-hidden rounded-full bg-border/40">
                <div className="h-full bg-cyan/70" style={{ width: `${dim.value}%` }} />
              </div>
              <span className={cn('w-6 shrink-0 text-right font-mono tabular-nums', scoreColor(dim.value))}>{dim.value}</span>
            </div>
          ))}
        </div>
      </div>
    </div>
  );
}

/* ------------------------------------------------------------------ 涨跌分布 */

export function DistributionWidget({ data }: { data: DashboardOverview }) {
  const buckets = data.distribution ?? [];
  const max = Math.max(...buckets.map((b) => b.count), 1);
  return (
    <div className="flex h-full flex-col">
      <SectionTitle icon={BarChart3} title="涨跌分布" hint={`合计 ${buckets.reduce((s, b) => s + b.count, 0)} 只`} />
      <div className="flex min-h-0 flex-1 items-end gap-1 pt-1">
        {buckets.map((bucket) => {
          const isUp = bucket.label.startsWith('>') || bucket.label.includes('0~') || bucket.label.startsWith('1~') || bucket.label.startsWith('3~');
          const isDown = bucket.label.startsWith('<') || bucket.label.startsWith('-');
          return (
            <div key={bucket.label} className="flex h-full min-w-0 flex-1 flex-col items-center justify-end gap-0.5">
              <span className="font-mono text-[10px] text-muted-text tabular-nums">{bucket.count}</span>
              <div
                className={cn('w-full rounded-t-sm', isUp ? 'bg-danger/70' : isDown ? 'bg-success/70' : 'bg-muted-text/50')}
                style={{ height: `${Math.max(1.5, (bucket.count / max) * 100)}%` }}
                title={`${bucket.label}: ${bucket.count} 只 (${bucket.pct.toFixed(1)}%)`}
              />
              <span className="w-full whitespace-nowrap text-center text-[9px] leading-tight text-muted-text">{bucket.label}</span>
            </div>
          );
        })}
      </div>
    </div>
  );
}

/* ------------------------------------------------------------------ 趋势强度 */

export function TrendWidget({ data }: { data: DashboardOverview }) {
  const t = data.trend;
  const bars = [
    { label: 'MA5', value: t.aboveMa5Pct },
    { label: 'MA20', value: t.aboveMa20Pct },
    { label: 'MA60', value: t.aboveMa60Pct },
  ];
  return (
    <div className="flex h-full flex-col">
      <SectionTitle
        icon={TrendingUp}
        title="趋势强度"
        hint={t.historyReady ? `${t.historyDays} 日档案 · ${t.historyCounted} 只` : '历史积累中'}
      />
      <div className="space-y-1.5">
        {bars.map((bar) => (
          <div key={bar.label} className="flex items-center gap-1.5">
            <span className="w-8 shrink-0 text-[10px] text-muted-text">{bar.label}</span>
            <div className="h-1.5 flex-1 overflow-hidden rounded-full bg-border/40">
              <div className="h-full bg-cyan/70" style={{ width: `${Math.min(100, bar.value)}%` }} />
            </div>
            <span className="w-10 shrink-0 text-right font-mono text-[10px] tabular-nums text-foreground">{bar.value.toFixed(1)}%</span>
          </div>
        ))}
      </div>
      <div className="mt-2 grid grid-cols-2 gap-1.5">
        <MiniMetric label="60日新高" value={`${t.newHigh} 只`} cls="text-danger" />
        <MiniMetric label="60日新低" value={`${t.newLow} 只`} cls="text-success" />
      </div>
      {!t.historyReady ? (
        <p className="mt-auto pt-2 text-[10px] leading-relaxed text-muted-text">
          本地日线档案 {t.historyDays}/{t.historyNeeded} 日，完成预热后自动解锁 MA 与新高新低。
        </p>
      ) : null}
    </div>
  );
}

/* ------------------------------------------------------------------ 活跃度 */

export function ActivityWidget({ data }: { data: DashboardOverview }) {
  const a = data.activity;
  return (
    <div className="flex h-full flex-col">
      <SectionTitle icon={Zap} title="市场活跃度" hint={`平均量比 ${a.volRatio.toFixed(2)}`} />
      <div className="grid flex-1 grid-cols-2 gap-1.5">
        <MiniMetric label="平均换手" value={`${a.avgTurnover.toFixed(2)}%`} />
        <MiniMetric label="高换手(≥5%)" value={`${a.highTurnover} 只`} />
        <MiniMetric label="放量股(量比≥1.5)" value={`${a.highVolRatio} 只`} />
        <MiniMetric label="放量占比" value={`${a.highVolPct.toFixed(1)}%`} />
      </div>
      <div className="mt-2 flex items-center justify-between rounded-md border border-border/40 bg-subtle-soft px-2 py-1">
        <span className="text-[10px] text-muted-text">两市成交额</span>
        <span className="font-mono text-xs font-semibold tabular-nums text-foreground">{fmtBigNum(data.amount.total, '元')}</span>
      </div>
    </div>
  );
}

/* ------------------------------------------------------------------ 涨停梯队 */

export function LimitLadderWidget({ data }: { data: DashboardOverview }) {
  const l = data.limit;
  const tiers = [...(l.tiers ?? [])].sort((a, b) => b.boards - a.boards);
  return (
    <div className="flex h-full flex-col">
      <SectionTitle icon={Flame} title="涨停梯队" hint={`最高 ${l.maxBoards} 板 · 封板率 ${l.sealRate.toFixed(0)}%`} />
      <div className="mb-2 flex flex-wrap gap-1 text-[10px]">
        <span className="rounded border border-danger/30 bg-danger/10 px-1.5 py-0.5 text-danger">涨停 {l.limitUp}</span>
        <span className="rounded border border-amber-400/30 bg-amber-400/10 px-1.5 py-0.5 text-amber-400">炸板 {l.broken}</span>
        <span className="rounded border border-success/30 bg-success/10 px-1.5 py-0.5 text-success">跌停 {l.limitDown}</span>
      </div>
      <div className="min-h-0 flex-1 space-y-1.5 overflow-y-auto pr-0.5">
        {tiers.length === 0 ? (
          <p className="text-[11px] text-muted-text">今日无涨停股池数据</p>
        ) : (
          tiers.map((tier) => (
            <div key={tier.boards} className="flex items-start gap-2">
              <span
                className={cn(
                  'shrink-0 rounded px-1 py-0.5 font-mono text-[10px] font-semibold tabular-nums',
                  tier.boards >= 3 ? 'bg-danger text-white' : tier.boards === 2 ? 'bg-danger/15 text-danger' : 'bg-elevated text-muted-text',
                )}
              >
                {tier.boards}板 · {tier.count}
              </span>
              <div className="flex min-w-0 flex-wrap gap-1">
                {tier.stocks.slice(0, 5).map((stock) => (
                  <Link
                    key={stock.symbol}
                    to={`/?stock=${encodeURIComponent(stock.symbol.split('.')[0])}`}
                    className="max-w-[9rem] truncate rounded border border-border/40 bg-subtle-soft px-1 py-0.5 text-[10px] text-foreground hover:border-cyan/40 hover:text-cyan"
                    title={`${stock.name} · ${stock.industry} · 成交 ${fmtBigNum(stock.amount)}`}
                  >
                    {stock.name}
                  </Link>
                ))}
                {tier.count > 5 ? <span className="self-center text-[10px] text-muted-text">+{tier.count - 5}</span> : null}
              </div>
            </div>
          ))
        )}
      </div>
    </div>
  );
}

/* ------------------------------------------------------------------ 概念/行业热度 */

function SectorRow({ item }: { item: DashboardSectorItem }) {
  return (
    <div className="flex items-center gap-1.5">
      <span className="min-w-0 flex-1 truncate text-[11px] text-foreground" title={`${item.name} · ${item.count} 只`}>
        {item.name}
        <span className="ml-1 text-[9px] text-muted-text">{item.count}</span>
      </span>
      {item.leader?.name ? (
        <Link
          to={`/?stock=${encodeURIComponent((item.leader.symbol || '').split('.')[0])}`}
          className="max-w-[4.5rem] shrink-0 truncate text-[10px] text-muted-text hover:text-cyan"
          title={item.leader.name}
        >
          {item.leader.name}
        </Link>
      ) : null}
      <span className={cn('shrink-0 font-mono text-[11px] tabular-nums', pctClass(item.avgPct))}>{fmtStockPct(item.avgPct)}</span>
    </div>
  );
}

export function HotRankWidget({ data, mode }: { data: DashboardOverview; mode: 'concept' | 'industry' }) {
  const rank = mode === 'concept' ? data.conceptRank : data.industryRank;
  return (
    <div className="flex h-full flex-col">
      <SectionTitle
        icon={Layers}
        title={mode === 'concept' ? '概念热度' : '行业热度'}
        hint={mode === 'concept' ? '新浪概念板块' : '新浪行业板块'}
        action={{ to: '/screening', label: '去选股' }}
      />
      <div className="grid min-h-0 flex-1 grid-cols-2 gap-2">
        <div className="min-w-0 space-y-0.5">
          <div className="mb-0.5 text-[10px] text-danger">领涨</div>
          {(rank?.leading ?? []).map((item) => <SectorRow key={`l-${item.name}`} item={item} />)}
        </div>
        <div className="min-w-0 space-y-0.5">
          <div className="mb-0.5 text-[10px] text-success">领跌</div>
          {(rank?.lagging ?? []).map((item) => <SectorRow key={`g-${item.name}`} item={item} />)}
        </div>
      </div>
    </div>
  );
}

/* ------------------------------------------------------------------ 个股榜 */

export function StockListWidget({
  title,
  icon,
  rows,
  metric,
}: {
  title: string;
  icon: typeof Activity;
  rows: DashboardStockRow[];
  metric: 'change' | 'amount' | 'turnover';
}) {
  return (
    <div className="flex h-full flex-col">
      <SectionTitle icon={icon} title={title} hint={`TOP ${rows.length}`} />
      <div className="min-h-0 flex-1 space-y-0.5 overflow-y-auto pr-0.5">
        {rows.length === 0 ? <p className="text-[11px] text-muted-text">暂无数据</p> : null}
        {rows.map((row, index) => (
          <div key={row.symbol} className="flex items-center gap-1.5 text-[11px]">
            <span className="w-3 shrink-0 font-mono text-[9px] text-muted-text tabular-nums">{index + 1}</span>
            <div className="min-w-0 flex-1 truncate">
              <StockName row={row} />
            </div>
            {metric === 'change' ? (
              <span className={cn('shrink-0 font-mono tabular-nums', pctClass(row.changePct))}>{fmtStockPct(row.changePct)}</span>
            ) : metric === 'amount' ? (
              <span className="shrink-0 font-mono text-[10px] tabular-nums text-muted-text">{fmtBigNum(row.amount)}</span>
            ) : (
              <span className="shrink-0 font-mono text-[10px] tabular-nums text-muted-text">
                {row.turnoverRate == null ? '—' : `${row.turnoverRate.toFixed(1)}%`}
              </span>
            )}
          </div>
        ))}
      </div>
    </div>
  );
}

/* ------------------------------------------------------------------ 市场分层 */

export function BoardActivityWidget({ data }: { data: DashboardOverview }) {
  const items = data.boards ?? [];
  const maxAmount = Math.max(...items.map((b) => b.amount), 1);
  return (
    <div className="flex h-full flex-col">
      <SectionTitle icon={TrendingDown} title="市场分层" hint="按成交额排序" />
      <div className="min-h-0 flex-1 space-y-1 overflow-y-auto pr-0.5">
        {items.map((board) => (
          <div key={board.board} className="flex items-center gap-1.5">
            <span className="w-12 shrink-0 text-[11px] text-foreground">{board.board}</span>
            <span className="w-8 shrink-0 font-mono text-[10px] tabular-nums text-muted-text">{board.count}</span>
            <div className="flex h-1.5 min-w-0 flex-1 overflow-hidden rounded-full bg-border/40">
              <div style={{ width: `${(board.up / Math.max(board.count, 1)) * 100}%` }} className="bg-danger/70" />
              <div style={{ width: `${(board.down / Math.max(board.count, 1)) * 100}%` }} className="bg-success/70" />
            </div>
            <span className={cn('w-9 shrink-0 text-right font-mono text-[10px] tabular-nums', 'text-muted-text')}>
              {(board.upPct).toFixed(0)}%
            </span>
            <div className="w-16 shrink-0 text-right">
              <div className="h-1 overflow-hidden rounded-full bg-border/30">
                <div className="h-full bg-cyan/50" style={{ width: `${(board.amount / maxAmount) * 100}%` }} />
              </div>
            </div>
          </div>
        ))}
      </div>
    </div>
  );
}

export const WIDGET_ICONS = { Activity, BarChart3, Flame, Gauge, Layers, Target, TrendingUp, Zap };
