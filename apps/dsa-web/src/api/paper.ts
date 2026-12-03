import apiClient from './index';

/** 模拟盘后端返回结构（snake_case 保持原样，页面内直接消费）。 */
export type PaperAccount = {
  id: string;
  name: string;
  status: 'active' | 'frozen';
  initial_cash: number;
  cash: number;
  latest_nav?: number | null;
  created_at?: string;
};

export type PaperHolding = {
  symbol: string;
  asset_type: string;
  qty: number;
  avg_cost: number;
  last_price: number;
  market_value: number;
  pnl: number;
  pnl_pct: number;
  available_qty: number;
};

export type PaperOverview = {
  initialized: boolean;
  account_id?: string;
  account_name?: string;
  status?: 'active' | 'frozen';
  queue_limit_orders?: boolean;
  cash?: number;
  market_value?: number;
  total?: number;
  total_pnl?: number;
  initial_cash?: number;
  estimating?: boolean;
  holdings?: PaperHolding[];
};

export type PaperOrder = {
  id: string;
  symbol: string;
  asset_type: string;
  side: 'buy' | 'sell';
  qty: number;
  order_type: 'market' | 'next_open' | 'close';
  status: 'pending' | 'filled' | 'expired' | 'cancelled';
  ref_price: number | null;
  postponed: number;
  source: string;
  created_at: string;
  filled_at?: string | null;
  fill_price?: number | null;
  fees?: number | null;
  reason?: string | null;
};

export type PaperFill = {
  seq: number;
  ts: string;
  date: string;
  order_id: string | null;
  symbol: string;
  asset_type: string;
  side: 'buy' | 'sell' | 'corp_action';
  qty: number;
  price: number;
  fee: number;
  kind: 'fill' | 'corp_action';
  factor?: number;
};

export type PaperNavPoint = {
  date: string;
  cash: number;
  mv: number;
  nav: number;
  benchmark_close?: number;
};

export type PaperStats = {
  rounds: number;
  win_rate: number;
  profit_loss_ratio: number | null;
  avg_holding_days: number;
  realized_pnl: number;
  max_drawdown: number | null;
};

export type PaperRound = {
  symbol: string;
  open_date: string;
  close_date: string;
  qty: number;
  pnl: number;
  pnl_pct: number;
  holding_days: number;
};

export type PaperAutoRule = {
  id: string;
  account_id: string;
  kind: 'rule' | 'strategy';
  match_id: number | string;
  side: 'buy' | 'sell';
  amount: number | null;
  asset_type?: 'stock' | 'etf' | null;
  auto_sell_enabled: boolean;
  auto_sell_profit_pct: number;
  cooldown_days: number;
  allow_reentry: boolean;
  enabled: boolean;
  last_triggered_at: string | null;
  created_at: string;
};

export type PaperCompareRow = {
  account_id: string;
  name: string;
  status: string;
  initial_cash: number;
  total: number;
  cash: number;
  market_value: number;
  total_pnl: number;
  pnl_pct: number;
  estimating: boolean;
  holdings_count: number;
  nav: PaperNavPoint[];
  last_nav_date: string | null;
  created_at?: string;
  rounds: number;
  win_rate: number;
  profit_loss_ratio: number | null;
  avg_holding_days: number;
  realized_pnl: number;
  max_drawdown: number | null;
  auto_rules: number;
};

export type PaperEngineStatus = {
  running: boolean;
  last_cycle_at: string | null;
  last_fills: number;
  last_settle_date: string | null;
  session_active: boolean;
  accounts: number;
  now: string;
};

export type PaperEvent = {
  ts: string;
  seq: number;
  event: string;
  account_id: string;
  account_name: string;
  date: string;
  symbol: string;
  side: string;
  qty: number;
  price: number;
  fee: number;
};

export type CreateOrderPayload = {
  account_id: string;
  symbol: string;
  side: 'buy' | 'sell';
  qty?: number;
  amount?: number;
  order_type?: 'market' | 'next_open' | 'close';
  ref_price?: number;
  asset_type?: 'stock' | 'etf';
};

export type CreateAccountPayload = {
  initial_cash: number;
  account_id?: string;
  name?: string;
  commission_pct?: number;
  stamp_tax_pct?: number;
  slippage_bps?: number;
  queue_limit_orders?: boolean;
};

export type CreateRulePayload = {
  account_id: string;
  match_kind: 'rule' | 'strategy';
  match_id: number | string;
  side?: 'buy' | 'sell';
  amount?: number;
  asset_type?: 'stock' | 'etf';
  auto_sell_enabled?: boolean;
  auto_sell_profit_pct?: number;
  cooldown_days?: number;
  allow_reentry?: boolean;
};

const BASE = '/api/v1/paper';

export const paperApi = {
  listAccounts: async () => (await apiClient.get<{ accounts: PaperAccount[] }>(`${BASE}/accounts`)).data,
  getAccount: async (accountId: string) =>
    (await apiClient.get<PaperAccount>(`${BASE}/account`, { params: { account_id: accountId } })).data,
  createAccount: async (payload: CreateAccountPayload) =>
    (await apiClient.post<PaperAccount>(`${BASE}/account`, payload)).data,
  deleteAccount: async (accountId: string, force = false) =>
    (
      await apiClient.delete<{ deleted: string }>(`${BASE}/account`, {
        params: { account_id: accountId, force },
      })
    ).data,
  updateSettings: async (payload: Record<string, unknown>) =>
    (await apiClient.post<PaperAccount>(`${BASE}/settings`, payload)).data,
  setStatus: async (accountId: string, status: 'active' | 'frozen') =>
    (await apiClient.post<PaperAccount>(`${BASE}/status`, { account_id: accountId, status })).data,

  overview: async (accountId: string) =>
    (await apiClient.get<PaperOverview>(`${BASE}/overview`, { params: { account_id: accountId } })).data,
  positions: async (accountId: string) =>
    (await apiClient.get<{ holdings: PaperHolding[] }>(`${BASE}/positions`, { params: { account_id: accountId } }))
      .data,

  createOrder: async (payload: CreateOrderPayload) =>
    (await apiClient.post<PaperOrder>(`${BASE}/orders`, payload)).data,
  listOrders: async (accountId: string) =>
    (await apiClient.get<{ orders: PaperOrder[] }>(`${BASE}/orders`, { params: { account_id: accountId } })).data,
  cancelOrder: async (accountId: string, orderId: string) =>
    (await apiClient.delete<PaperOrder>(`${BASE}/orders/${orderId}`, { params: { account_id: accountId } })).data,

  trades: async (accountId: string) =>
    (await apiClient.get<{ trades: PaperFill[] }>(`${BASE}/trades`, { params: { account_id: accountId } })).data,
  nav: async (accountId: string) =>
    (
      await apiClient.get<{ nav: PaperNavPoint[]; initial_cash: number; benchmark_close: number | null }>(
        `${BASE}/nav`,
        { params: { account_id: accountId } },
      )
    ).data,
  stats: async (accountId: string) =>
    (await apiClient.get<PaperStats>(`${BASE}/stats`, { params: { account_id: accountId } })).data,
  rounds: async (accountId: string) =>
    (await apiClient.get<{ rounds: PaperRound[] }>(`${BASE}/rounds`, { params: { account_id: accountId } })).data,
  compare: async () => (await apiClient.get<{ accounts: PaperCompareRow[] }>(`${BASE}/compare`)).data,

  rebuild: async (accountId: string) =>
    (await apiClient.post<{ positions: Record<string, unknown> }>(`${BASE}/rebuild`, null, { params: { account_id: accountId } }))
      .data,
  settle: async (day?: string, accountId?: string) =>
    (await apiClient.post<{ day: string }>(`${BASE}/settle`, { day, account_id: accountId })).data,

  listRules: async (accountId: string) =>
    (await apiClient.get<{ rules: PaperAutoRule[] }>(`${BASE}/auto_rules`, { params: { account_id: accountId } }))
      .data,
  addRule: async (payload: CreateRulePayload) => (await apiClient.post<PaperAutoRule>(`${BASE}/auto_rules`, payload)).data,
  updateRule: async (accountId: string, ruleId: string, payload: Record<string, unknown>) =>
    (await apiClient.patch<PaperAutoRule>(`${BASE}/auto_rules/${ruleId}`, { account_id: accountId, ...payload }))
      .data,
  removeRule: async (accountId: string, ruleId: string) =>
    (await apiClient.delete<{ removed: string }>(`${BASE}/auto_rules/${ruleId}`, { params: { account_id: accountId } }))
      .data,

  createArena: async (payload: Record<string, unknown>) =>
    (await apiClient.post<{ created: Array<{ account_id: string; rule_id: string }> }>(`${BASE}/arena/batch_create`, payload))
      .data,

  engineStatus: async () => (await apiClient.get<PaperEngineStatus>(`${BASE}/engine/status`)).data,
  engineStart: async () => (await apiClient.post<PaperEngineStatus>(`${BASE}/engine/start`)).data,
  engineStop: async () => (await apiClient.post<PaperEngineStatus>(`${BASE}/engine/stop`)).data,
  engineTick: async () =>
    (await apiClient.post<{ fills: number; auto: Record<string, number> }>(`${BASE}/engine/tick`)).data,
  events: async (limit = 50) =>
    (await apiClient.get<{ events: PaperEvent[] }>(`${BASE}/events`, { params: { limit } })).data,
};

export default paperApi;
