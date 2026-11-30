import apiClient from './index';
import { toCamelCase } from './utils';

/**
 * 市场看板（移植自 tick-stock-panel 的 OverviewMarket 契约）。
 *
 * 后端口径：`changePct` 为小数（0.0123 = +1.23%），`upPct / downPct / sealRate`
 * 等比例为百分数；指数 `changePct` 为百分数。
 */

export type DashboardStockRow = {
  symbol: string;
  name: string;
  close: number | null;
  changePct: number | null;
  amount: number | null;
  turnoverRate: number | null;
  board: string;
};

export type DashboardIndexQuote = {
  symbol: string;
  name: string;
  lastPrice: number | null;
  changePct: number | null;
  changeAmount: number | null;
};

export type DashboardBreadth = {
  total: number;
  up: number;
  down: number;
  flat: number;
  upPct: number;
  downPct: number;
  avgPct: number;
  medianPct: number;
  strongUp: number;
  strongDown: number;
};

export type DashboardBoardBreakdown = {
  board: string;
  count: number;
  up: number;
  down: number;
  upPct: number;
  amount: number;
};

export type DashboardDistributionBucket = {
  label: string;
  count: number;
  pct: number;
};

export type DashboardLimitTierStock = {
  symbol: string;
  name: string;
  amount: number;
  boards: number;
  industry: string;
};

export type DashboardLimitTier = {
  boards: number;
  count: number;
  stocks: DashboardLimitTierStock[];
};

export type DashboardLimit = {
  limitUp: number;
  broken: number;
  failed: number;
  limitDown: number;
  maxBoards: number;
  sealRate: number;
  tiers: DashboardLimitTier[];
  sealedReady: boolean;
  fakeUp: number;
  fakeDown: number;
  source?: string;
};

export type DashboardTrend = {
  aboveMa5: number;
  aboveMa20: number;
  aboveMa60: number;
  aboveMa5Pct: number;
  aboveMa20Pct: number;
  aboveMa60Pct: number;
  newHigh: number;
  newLow: number;
  historyReady: boolean;
  historyDays: number;
  historyNeeded: number;
  historyCounted: number;
};

export type DashboardActivity = {
  avgTurnover: number;
  highTurnover: number;
  highVolRatio: number;
  highVolPct: number;
  volRatio: number;
};

export type DashboardRadarPoint = { key: string; label: string; value: number };

export type DashboardEmotionDimension = {
  key: string;
  label: string;
  value: number;
  weight: number;
  invert: boolean;
};

export type DashboardEmotion = {
  score: number;
  label: string;
  dimensions: DashboardEmotionDimension[];
  thresholds: Record<string, number>;
};

export type DashboardSectorItem = {
  name: string;
  count: number;
  avgPct: number;
  upCount: number;
  downCount: number;
  amount: number;
  leader: { symbol: string; name: string; changePct: number };
};

export type DashboardSectorRank = {
  leading: DashboardSectorItem[];
  lagging: DashboardSectorItem[];
};

export type DashboardMonitorStatus = {
  enabled: boolean;
  running: boolean;
  phase: string | null;
  intervalSeconds: number | null;
  lastPollAt: string | null;
  lastLatencyMs: number | null;
  count: number | null;
  total: number | null;
  polls: number | null;
  errors: number | null;
  lastError: string | null;
  source: string | null;
  sessionActive?: boolean;
  marketTime?: string | null;
  clockOffsetSeconds?: number | null;
  coverage?: number;
};

export type DashboardMonitorRow = {
  code: string;
  name: string;
  price: number | null;
  changePct: number | null;
  amount: number | null;
  volume: number | null;
  speed?: number | null;
};

export type DashboardOverview = {
  asOf: string;
  dataTime: string;
  quoteStatus: {
    enabled: boolean;
    running: boolean;
    quoteAgeMs: number;
    isTradingHours: boolean;
    mode: string;
    source: string;
    watchlistSymbolCount: number;
    monitor?: DashboardMonitorStatus;
  };
  indices: DashboardIndexQuote[];
  breadth: DashboardBreadth;
  amount: { total: number; avg: number };
  boards: DashboardBoardBreakdown[];
  limit: DashboardLimit;
  distribution: DashboardDistributionBucket[];
  trend: DashboardTrend;
  activity: DashboardActivity;
  radar: DashboardRadarPoint[];
  emotion: DashboardEmotion;
  topGainers: DashboardStockRow[];
  topLosers: DashboardStockRow[];
  turnoverLeaders: DashboardStockRow[];
  activeLeaders: DashboardStockRow[];
  conceptRank: DashboardSectorRank;
  industryRank: DashboardSectorRank;
  tiersRaw: { boards: number; count: number }[];
};

export type DashboardHistoryStatus = {
  running: boolean;
  total: number;
  done: number;
  failed: number;
  startedAt: string | null;
  finishedAt: string | null;
  error: string | null;
  trigger: string | null;
  coverage: {
    days: number;
    bars: number;
    symbols: number;
    readySymbols: number;
    totalSymbols: number;
    neededDays: number;
    ready: boolean;
    error?: string;
  };
};

export type DashboardEmotionConfig = {
  config: Record<string, unknown>;
  defaults: Record<string, unknown>;
  dimensionOrder: string[];
  labels: { key: string; name: string }[];
};

export const dashboardApi = {
  async getOverview(refresh = false): Promise<DashboardOverview> {
    const response = await apiClient.get('/api/v1/dashboard/overview', {
      params: refresh ? { refresh: true } : undefined,
      timeout: 60000,
    });
    return toCamelCase<DashboardOverview>(response.data);
  },

  async getHistoryStatus(): Promise<DashboardHistoryStatus> {
    const response = await apiClient.get('/api/v1/dashboard/history');
    return toCamelCase<DashboardHistoryStatus>(response.data);
  },

  async startWarmup(force = false): Promise<DashboardHistoryStatus> {
    const response = await apiClient.post(
      '/api/v1/dashboard/history/warmup',
      undefined,
      { params: force ? { force: true } : undefined },
    );
    return toCamelCase<DashboardHistoryStatus>(response.data);
  },

  async getEmotionConfig(): Promise<DashboardEmotionConfig> {
    const response = await apiClient.get('/api/v1/dashboard/emotion/config');
    return toCamelCase<DashboardEmotionConfig>(response.data);
  },

  async saveEmotionConfig(config: Record<string, unknown>): Promise<DashboardEmotionConfig> {
    const response = await apiClient.put('/api/v1/dashboard/emotion/config', config);
    return toCamelCase<DashboardEmotionConfig>(response.data);
  },

  async getMonitorStatus(): Promise<DashboardMonitorStatus> {
    const response = await apiClient.get('/api/v1/dashboard/monitor/status');
    return toCamelCase<DashboardMonitorStatus>(response.data);
  },

  async startMonitor(intervalSeconds?: number): Promise<DashboardMonitorStatus> {
    const response = await apiClient.post(
      '/api/v1/dashboard/monitor/start',
      undefined,
      { params: intervalSeconds ? { interval: intervalSeconds } : undefined },
    );
    return toCamelCase<DashboardMonitorStatus>(response.data);
  },

  async stopMonitor(): Promise<DashboardMonitorStatus> {
    const response = await apiClient.post('/api/v1/dashboard/monitor/stop');
    return toCamelCase<DashboardMonitorStatus>(response.data);
  },

  async getMovers(limit = 20): Promise<{
    movers: {
      gainers: DashboardMonitorRow[];
      losers: DashboardMonitorRow[];
      speed: DashboardMonitorRow[];
    };
    status: DashboardMonitorStatus;
  }> {
    const response = await apiClient.get('/api/v1/dashboard/monitor/movers', { params: { limit } });
    return toCamelCase(response.data);
  },
};
