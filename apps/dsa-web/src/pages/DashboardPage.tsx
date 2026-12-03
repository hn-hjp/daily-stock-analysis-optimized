import { useCallback, useEffect, useMemo, useState } from 'react';
import {
  Activity,
  BarChart3,
  CheckCircle2,
  Database,
  Flame,
  Gauge,
  Layers,
  LayoutGrid,
  Pause,
  Play,
  RefreshCw,
  RotateCcw,
  Target,
  TrendingDown,
  TrendingUp,
  Zap,
} from 'lucide-react';
import { AppPage } from '../components/common/AppPage';
import { PageHeader } from '../components/common/PageHeader';
import { Button } from '../components/common/Button';
import { Loading } from '../components/common/Loading';
import { cn } from '../utils/cn';
import { dashboardApi } from '../api/dashboard';
import type { DashboardHistoryStatus, DashboardOverview } from '../api/dashboard';
import {
  ActivityWidget,
  BoardActivityWidget,
  BreadthWidget,
  DistributionWidget,
  EmotionRadarWidget,
  HotRankWidget,
  IndexTicker,
  KpiCell,
  LimitLadderWidget,
  SectionTitle,
  StockListWidget,
  TrendWidget,
  fmtBigNum,
  fmtStockPct,
  scoreColor,
} from '../components/dashboard/widgets';

/* ------------------------------------------------------------------ 布局定义 */

type WidgetId =
  | 'indices'
  | 'breadth'
  | 'emotion'
  | 'distribution'
  | 'trend'
  | 'activity'
  | 'limit'
  | 'concept'
  | 'industry'
  | 'gainers'
  | 'losers'
  | 'turnover'
  | 'active'
  | 'boards';

type WidgetMeta = { id: WidgetId; title: string; span: 3 | 4 | 6 | 12; icon: typeof Activity };

const WIDGET_CATALOG: Record<WidgetId, WidgetMeta> = {
  indices: { id: 'indices', title: '核心指数', span: 6, icon: Gauge },
  breadth: { id: 'breadth', title: '涨跌广度', span: 3, icon: BarChart3 },
  emotion: { id: 'emotion', title: '情绪雷达', span: 3, icon: Target },
  distribution: { id: 'distribution', title: '涨跌分布', span: 4, icon: BarChart3 },
  trend: { id: 'trend', title: '趋势强度', span: 4, icon: TrendingUp },
  activity: { id: 'activity', title: '市场活跃度', span: 4, icon: Zap },
  limit: { id: 'limit', title: '涨停梯队', span: 6, icon: Flame },
  concept: { id: 'concept', title: '概念热度', span: 6, icon: Layers },
  industry: { id: 'industry', title: '行业热度', span: 6, icon: Layers },
  gainers: { id: 'gainers', title: '领涨榜', span: 3, icon: TrendingUp },
  losers: { id: 'losers', title: '领跌榜', span: 3, icon: TrendingDown },
  turnover: { id: 'turnover', title: '成交额榜', span: 3, icon: BarChart3 },
  active: { id: 'active', title: '换手榜', span: 3, icon: Zap },
  boards: { id: 'boards', title: '市场分层', span: 6, icon: TrendingDown },
};

const DEFAULT_ORDER: WidgetId[] = [
  'indices', 'breadth', 'emotion',
  'distribution', 'trend', 'activity',
  'limit', 'concept',
  'gainers', 'losers', 'turnover', 'active',
  'industry', 'boards',
];

const STORAGE_KEY = 'dsa.dashboard.layout.v1';

// Tailwind 需要静态类名，因此把 12 栅格的跨度映射成字面量类
const SPAN_CLASS: Record<number, string> = {
  3: 'sm:col-span-1 xl:col-span-3',
  4: 'sm:col-span-2 xl:col-span-4',
  6: 'sm:col-span-2 xl:col-span-6',
  12: 'sm:col-span-2 xl:col-span-12',
};

type LayoutState = { order: WidgetId[]; hidden: WidgetId[]; spans: Partial<Record<WidgetId, 3 | 4 | 6 | 12>> };

const defaultLayout = (): LayoutState => ({ order: [...DEFAULT_ORDER], hidden: [], spans: {} });

function loadLayout(): LayoutState {
  try {
    const raw = localStorage.getItem(STORAGE_KEY);
    if (!raw) return defaultLayout();
    const parsed = JSON.parse(raw) as Partial<LayoutState>;
    const order = (parsed.order ?? []).filter((id): id is WidgetId => id in WIDGET_CATALOG);
    const missing = DEFAULT_ORDER.filter((id) => !order.includes(id));
    return {
      order: [...order, ...missing],
      hidden: (parsed.hidden ?? []).filter((id): id is WidgetId => id in WIDGET_CATALOG),
      spans: parsed.spans ?? {},
    };
  } catch {
    return defaultLayout();
  }
}

function saveLayout(layout: LayoutState) {
  try {
    localStorage.setItem(STORAGE_KEY, JSON.stringify(layout));
  } catch {
    /* 忽略存储异常 */
  }
}

/* ------------------------------------------------------------------ 页面 */

export function DashboardPage() {
  const [data, setData] = useState<DashboardOverview | null>(null);
  const [loading, setLoading] = useState(true);
  const [refreshing, setRefreshing] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [historyStatus, setHistoryStatus] = useState<DashboardHistoryStatus | null>(null);
  const [warming, setWarming] = useState(false);
  const [layout, setLayout] = useState<LayoutState>(() => loadLayout());
  const [editing, setEditing] = useState(false);
  const [monitorBusy, setMonitorBusy] = useState(false);

  const load = useCallback(async (force = false) => {
    if (force) setRefreshing(true);
    setError(null);
    try {
      const payload = await dashboardApi.getOverview(force);
      setData(payload);
    } catch (err) {
      const message = err instanceof Error ? err.message : '看板数据加载失败';
      setError(message);
    } finally {
      setLoading(false);
      setRefreshing(false);
    }
  }, []);

  const toggleMonitor = useCallback(async () => {
    setMonitorBusy(true);
    try {
      const running = Boolean(data?.quoteStatus.monitor?.running);
      if (running) {
        await dashboardApi.stopMonitor();
      } else {
        await dashboardApi.startMonitor();
      }
      await load(true);
    } catch (err) {
      setError(err instanceof Error ? err.message : '监控开关失败');
    } finally {
      setMonitorBusy(false);
    }
  }, [data?.quoteStatus.monitor?.running, load]);

  useEffect(() => {
    void load(false);
    const timer = window.setInterval(() => void load(false), 60000);
    return () => window.clearInterval(timer);
  }, [load]);

  useEffect(() => {
    void dashboardApi
      .getHistoryStatus()
      .then(setHistoryStatus)
      .catch(() => undefined);
  }, []);

  useEffect(() => {
    saveLayout(layout);
  }, [layout]);

  const warmupPct = useMemo(() => {
    const cov = historyStatus?.coverage;
    if (!cov) return 0;
    if (historyStatus?.running && historyStatus.total > 0) {
      return Math.round((historyStatus.done / historyStatus.total) * 100);
    }
    if (!cov.totalSymbols) return 0;
    return Math.round((cov.readySymbols / cov.totalSymbols) * 100);
  }, [historyStatus]);

  const startWarmup = useCallback(async () => {
    setWarming(true);
    try {
      const status = await dashboardApi.startWarmup(false);
      setHistoryStatus(status);
    } catch {
      /* 忽略，状态轮询会兜底 */
    } finally {
      setWarming(false);
    }
  }, []);

  // 预热进行中：轮询进度，完成后再刷新看板（趋势卡片随之解锁）
  useEffect(() => {
    if (!historyStatus?.running) return undefined;
    const timer = window.setInterval(() => {
      void dashboardApi
        .getHistoryStatus()
        .then((status) => {
          setHistoryStatus(status);
          if (!status.running) void load(true);
        })
        .catch(() => undefined);
    }, 5000);
    return () => window.clearInterval(timer);
  }, [historyStatus, load]);

  const moveWidget = (id: WidgetId, direction: -1 | 1) => {
    setLayout((prev) => {
      const order = [...prev.order];
      const index = order.indexOf(id);
      const target = index + direction;
      if (index < 0 || target < 0 || target >= order.length) return prev;
      [order[index], order[target]] = [order[target], order[index]];
      return { ...prev, order };
    });
  };

  const toggleWidget = (id: WidgetId) => {
    setLayout((prev) => ({
      ...prev,
      hidden: prev.hidden.includes(id) ? prev.hidden.filter((x) => x !== id) : [...prev.hidden, id],
    }));
  };

  const cycleSpan = (id: WidgetId) => {
    const current = layout.spans[id] ?? WIDGET_CATALOG[id].span;
    const next = current === 3 ? 4 : current === 4 ? 6 : current === 6 ? 12 : 3;
    setLayout((prev) => ({ ...prev, spans: { ...prev.spans, [id]: next } }));
  };

  const renderWidget = (id: WidgetId) => {
    if (!data) return null;
    switch (id) {
      case 'indices':
        return <IndexTicker data={data} />;
      case 'breadth':
        return <BreadthWidget data={data} />;
      case 'emotion':
        return <EmotionRadarWidget data={data} />;
      case 'distribution':
        return <DistributionWidget data={data} />;
      case 'trend':
        return <TrendWidget data={data} />;
      case 'activity':
        return <ActivityWidget data={data} />;
      case 'limit':
        return <LimitLadderWidget data={data} />;
      case 'concept':
        return <HotRankWidget data={data} mode="concept" />;
      case 'industry':
        return <HotRankWidget data={data} mode="industry" />;
      case 'gainers':
        return <StockListWidget title="领涨榜" icon={TrendingUp} rows={data.topGainers} metric="change" />;
      case 'losers':
        return <StockListWidget title="领跌榜" icon={TrendingDown} rows={data.topLosers} metric="change" />;
      case 'turnover':
        return <StockListWidget title="成交额榜" icon={BarChart3} rows={data.turnoverLeaders} metric="amount" />;
      case 'active':
        return <StockListWidget title="换手榜" icon={Zap} rows={data.activeLeaders} metric="turnover" />;
      case 'boards':
        return <BoardActivityWidget data={data} />;
      default:
        return null;
    }
  };

  const visible = layout.order.filter((id) => !layout.hidden.includes(id));

  return (
    <AppPage className="max-w-[1600px]">
      <PageHeader
        eyebrow="MARKET DASHBOARD"
        title="市场看板"
        description="全市场广度、情绪、涨停梯队与板块热度的一屏总览（移植自 tick-stock-panel 看板模块）。"
        actions={
          <>
            {data ? (
              <span className="hidden items-center gap-1.5 rounded-full border border-border/60 bg-elevated/60 px-3 py-1.5 text-xs text-secondary-text sm:inline-flex">
                <span className={cn('h-1.5 w-1.5 rounded-full', data.quoteStatus.running ? 'animate-pulse bg-danger' : 'bg-muted-text')} />
                {data.quoteStatus.running ? '盘中实时' : '收盘数据'} · {data.dataTime}
              </span>
            ) : null}
            {data?.quoteStatus.monitor?.enabled ? (
              <span
                className={cn(
                  'hidden items-center gap-1.5 rounded-full border px-3 py-1.5 text-xs sm:inline-flex',
                  data.quoteStatus.monitor.running
                    ? 'border-success/40 bg-success/10 text-success'
                    : 'border-border/60 bg-elevated/60 text-secondary-text',
                )}
                aria-label={
                  data.quoteStatus.monitor.lastError
                    ? `最近错误：${data.quoteStatus.monitor.lastError}`
                    : `行情时间 ${data.quoteStatus.monitor.marketTime ?? '-'} · 轮询 ${data.quoteStatus.monitor.polls ?? 0} 次`
                }
              >
                <span className={cn('h-1.5 w-1.5 rounded-full', data.quoteStatus.monitor.running ? 'animate-pulse bg-success' : 'bg-muted-text')} />
                同花顺监控 · {data.quoteStatus.monitor.intervalSeconds ?? 5}s
                {data.quoteStatus.monitor.running
                  ? ` · ${data.quoteStatus.monitor.count ?? 0}/${data.quoteStatus.monitor.total ?? 0} 只`
                  : data.quoteStatus.monitor.sessionActive === false
                    ? ' · 非交易时段'
                    : ' · 未运行'}
                {data.quoteStatus.monitor.running && data.quoteStatus.monitor.lastLatencyMs != null
                  ? ` · ${data.quoteStatus.monitor.lastLatencyMs}ms`
                  : ''}
              </span>
            ) : null}
            {data?.quoteStatus.monitor?.enabled ? (
              <Button
                variant="secondary"
                onClick={() => void toggleMonitor()}
                disabled={monitorBusy}
              >
                {data.quoteStatus.monitor.running ? (
                  <Pause className="h-4 w-4" aria-hidden="true" />
                ) : (
                  <Play className="h-4 w-4" aria-hidden="true" />
                )}
                {data.quoteStatus.monitor.running ? '停止监控' : '开启监控'}
              </Button>
            ) : null}
            <Button variant="secondary" onClick={() => setEditing((prev) => !prev)}>
              <LayoutGrid className="h-4 w-4" aria-hidden="true" />
              {editing ? '完成布局' : '自定义布局'}
            </Button>
            <Button onClick={() => void load(true)} disabled={refreshing}>
              <RefreshCw className={cn('h-4 w-4', refreshing && 'animate-spin')} aria-hidden="true" />
              {refreshing ? '刷新中' : '刷新'}
            </Button>
          </>
        }
      />

      {loading && !data ? (
        <div className="mt-8">
          <Loading />
        </div>
      ) : null}

      {error && !data ? (
        <div className="mt-4 rounded-xl border border-danger/30 bg-danger/10 px-4 py-3 text-sm text-danger">
          看板数据加载失败：{error}
          <button type="button" className="ml-2 underline" onClick={() => void load(true)}>
            重试
          </button>
        </div>
      ) : null}

      {data ? (
        <>
          {/* KPI 概览条 */}
          <section className="mt-3 grid grid-cols-2 gap-2 md:grid-cols-3 xl:grid-cols-6">
            <KpiCell
              label="涨跌家数"
              value={`${data.breadth.up} / ${data.breadth.down}`}
              sub={`上涨占比 ${data.breadth.upPct.toFixed(1)}%`}
              tone={data.breadth.up >= data.breadth.down ? 'bull' : 'bear'}
            />
            <KpiCell
              label="平均涨跌"
              value={fmtStockPct(data.breadth.avgPct)}
              sub={`中位 ${fmtStockPct(data.breadth.medianPct)}`}
              tone={data.breadth.avgPct >= 0 ? 'bull' : 'bear'}
            />
            <KpiCell
              label="涨停 / 跌停"
              value={`${data.limit.limitUp} / ${data.limit.limitDown}`}
              sub={`炸板 ${data.limit.broken} · 最高 ${data.limit.maxBoards} 板`}
              tone="bull"
            />
            <KpiCell label="两市成交额" value={fmtBigNum(data.amount.total, '元')} sub={`均 ${fmtBigNum(data.amount.avg)}`} />
            <KpiCell label="平均换手" value={`${data.activity.avgTurnover.toFixed(2)}%`} sub={`放量 ${data.activity.highVolPct.toFixed(1)}%`} />
            <KpiCell
              label="情绪评分"
              value={
                <span className={scoreColor(data.emotion.score)}>
                  {data.emotion.score}
                  <span className="ml-1 text-xs font-normal">{data.emotion.label}</span>
                </span>
              }
              sub={`${data.quoteStatus.source} · ${data.asOf}`}
              tone="accent"
            />
          </section>

          {/* 历史档案预热提示 */}
          {historyStatus ? (
            <section className="mt-2 flex flex-wrap items-center gap-3 rounded-xl border border-border/60 bg-elevated/40 px-3 py-2">
              <Database className="h-4 w-4 shrink-0 text-cyan" aria-hidden="true" />
              <div className="min-w-0 flex-1 text-xs text-secondary-text">
                {historyStatus.coverage?.ready ? (
                  <>趋势档案已就绪：{historyStatus.coverage.days} 个交易日 · {historyStatus.coverage.readySymbols}/{historyStatus.coverage.totalSymbols} 只标的</>
                ) : (
                  <>
                    趋势卡片需要 60 日全市场日线档案：
                    <span className="ml-1 font-mono text-foreground">
                      {historyStatus.running
                        ? `预热中 ${historyStatus.done}/${historyStatus.total}`
                        : `已覆盖 ${historyStatus.coverage?.readySymbols ?? 0}/${historyStatus.coverage?.totalSymbols ?? 0} 只`}
                    </span>
                    {historyStatus.running ? <span className="ml-1 text-muted-text">（{warmupPct}%）</span> : null}
                  </>
                )}
              </div>
              {historyStatus.running ? (
                <div className="h-1.5 w-40 overflow-hidden rounded-full bg-border/40">
                  <div className="h-full bg-cyan" style={{ width: `${warmupPct}%` }} />
                </div>
              ) : !historyStatus.coverage?.ready ? (
                <Button variant="secondary" onClick={() => void startWarmup()} disabled={warming}>
                  <CheckCircle2 className="h-4 w-4" aria-hidden="true" />
                  {warming ? '启动中' : '开始预热'}
                </Button>
              ) : (
                <Button variant="ghost" onClick={() => void startWarmup()} disabled={warming}>
                  <RefreshCw className="h-4 w-4" aria-hidden="true" />
                  增量补齐
                </Button>
              )}
            </section>
          ) : null}

          {/* 布局编辑面板 */}
          {editing ? (
            <section className="mt-3 rounded-xl border border-border/60 bg-elevated/40 p-3">
              <div className="mb-2 flex items-center justify-between">
                <SectionTitle icon={LayoutGrid} title="组件管理" hint="顺序 / 宽度 / 显隐，保存于本机浏览器" />
                <Button variant="secondary" onClick={() => setLayout(defaultLayout())}>
                  <RotateCcw className="h-4 w-4" aria-hidden="true" />
                  恢复默认
                </Button>
              </div>
              <div className="flex flex-wrap gap-1.5">
                {(Object.keys(WIDGET_CATALOG) as WidgetId[]).map((id) => {
                  const meta = WIDGET_CATALOG[id];
                  const hidden = layout.hidden.includes(id);
                  return (
                    <div
                      key={id}
                      className={cn(
                        'flex items-center gap-1 rounded-lg border px-2 py-1 text-[11px]',
                        hidden ? 'border-border/40 bg-subtle-soft text-muted-text' : 'border-cyan/30 bg-cyan/5 text-foreground',
                      )}
                    >
                      <meta.icon className="h-3 w-3 opacity-70" aria-hidden="true" />
                      <span>{meta.title}</span>
                      <button type="button" className="rounded px-1 text-muted-text hover:text-cyan" onClick={() => toggleWidget(id)}>
                        {hidden ? '显示' : '隐藏'}
                      </button>
                      {!hidden ? (
                        <>
                          <button type="button" className="rounded px-1 text-muted-text hover:text-cyan" onClick={() => moveWidget(id, -1)}>
                            ↑
                          </button>
                          <button type="button" className="rounded px-1 text-muted-text hover:text-cyan" onClick={() => moveWidget(id, 1)}>
                            ↓
                          </button>
                          <button type="button" className="rounded px-1 font-mono text-muted-text hover:text-cyan" onClick={() => cycleSpan(id)}>
                            {layout.spans[id] ?? meta.span}栏
                          </button>
                        </>
                      ) : null}
                    </div>
                  );
                })}
              </div>
            </section>
          ) : null}

          {/* 组件网格 */}
          <section className="mt-3 grid grid-cols-1 gap-2.5 sm:grid-cols-2 xl:grid-cols-12 auto-rows-[236px]">
            {visible.map((id) => {
              const span = layout.spans[id] ?? WIDGET_CATALOG[id].span;
              return (
                <div
                  key={id}
                  className={cn(
                    'min-w-0 overflow-hidden rounded-xl border border-border bg-elevated/50 p-2.5 shadow-[0_2px_10px_hsl(var(--border)/0.25)]',
                    SPAN_CLASS[span] ?? SPAN_CLASS[6],
                  )}
                >
                  {renderWidget(id)}
                </div>
              );
            })}
          </section>

          <p className="mt-3 text-[11px] leading-relaxed text-muted-text">
            数据来源：腾讯行情（全市场快照 / 指数）、东方财富涨停·炸板·跌停股池、新浪概念与行业板块、本地日线档案（MA 与新高新低）。
            指标口径与 tick-stock-panel 保持一致；本机网络不可达的东财 push2 行情已用腾讯批量行情替代。
          </p>
        </>
      ) : null}
    </AppPage>
  );
}

export default DashboardPage;
