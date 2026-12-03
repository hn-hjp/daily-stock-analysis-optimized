import type React from 'react';
import { useCallback, useEffect, useMemo, useState } from 'react';
import { Activity, Plus, RefreshCw, Trash2, Wallet } from 'lucide-react';
import {
  CartesianGrid,
  Legend,
  Line,
  LineChart,
  ResponsiveContainer,
  Tooltip,
  XAxis,
  YAxis,
} from 'recharts';
import { paperApi } from '../api/paper';
import type {
  PaperAccount,
  PaperAutoRule,
  PaperCompareRow,
  PaperEngineStatus,
  PaperFill,
  PaperNavPoint,
  PaperOrder,
  PaperOverview,
  PaperRound,
  PaperStats,
} from '../api/paper';
import type { ParsedApiError } from '../api/error';
import { getParsedApiError } from '../api/error';
import {
  ApiErrorAlert,
  AppPage,
  Badge,
  Button,
  Card,
  ConfirmDialog,
  EmptyState,
  Input,
  PageHeader,
  Select,
} from '../components/common';

const DEFAULT_ACCOUNT = 'default';

function money(value?: number | null): string {
  if (value == null || !Number.isFinite(value)) return '--';
  return value.toLocaleString('zh-CN', { minimumFractionDigits: 2, maximumFractionDigits: 2 });
}

function signed(value?: number | null, suffix = ''): string {
  if (value == null || !Number.isFinite(value)) return '--';
  return `${value > 0 ? '+' : ''}${value.toFixed(2)}${suffix}`;
}

/** A 股习惯：红涨绿跌。 */
function pnlTone(value?: number | null): string {
  if (value == null || !Number.isFinite(value) || value === 0) return 'text-secondary-text';
  return value > 0 ? 'text-price-up' : 'text-price-down';
}

const ORDER_TYPE_LABELS: Record<string, string> = {
  market: '即时（盘中快照价）',
  next_open: '次日开盘',
  close: '当日收盘',
};

const ORDER_STATUS_LABELS: Record<string, string> = {
  pending: '待成交',
  filled: '已成交',
  expired: '已过期',
  cancelled: '已撤销',
};

const ORDER_STATUS_BADGE: Record<string, 'success' | 'warning' | 'danger' | 'default'> = {
  pending: 'warning',
  filled: 'success',
  expired: 'default',
  cancelled: 'danger',
};

type OrderForm = {
  symbol: string;
  side: 'buy' | 'sell';
  sizeMode: 'qty' | 'amount';
  qty: string;
  amount: string;
  refPrice: string;
  orderType: 'market' | 'next_open' | 'close';
  assetType: '' | 'stock' | 'etf';
};

const EMPTY_ORDER: OrderForm = {
  symbol: '',
  side: 'buy',
  sizeMode: 'qty',
  qty: '100',
  amount: '',
  refPrice: '',
  orderType: 'market',
  assetType: '',
};

type RuleForm = {
  kind: 'rule' | 'strategy';
  matchId: string;
  side: 'buy' | 'sell';
  amount: string;
  cooldown: string;
  autoSell: boolean;
  autoSellPct: string;
  allowReentry: boolean;
};

const EMPTY_RULE: RuleForm = {
  kind: 'rule',
  matchId: '',
  side: 'buy',
  amount: '',
  cooldown: '1',
  autoSell: false,
  autoSellPct: '5',
  allowReentry: false,
};

const PaperPage: React.FC = () => {
  const [accounts, setAccounts] = useState<PaperAccount[]>([]);
  const [accountId, setAccountId] = useState<string>(DEFAULT_ACCOUNT);
  const [overview, setOverview] = useState<PaperOverview | null>(null);
  const [orders, setOrders] = useState<PaperOrder[]>([]);
  const [trades, setTrades] = useState<PaperFill[]>([]);
  const [nav, setNav] = useState<PaperNavPoint[]>([]);
  const [stats, setStats] = useState<PaperStats | null>(null);
  const [rounds, setRounds] = useState<PaperRound[]>([]);
  const [rules, setRules] = useState<PaperAutoRule[]>([]);
  const [compare, setCompare] = useState<PaperCompareRow[]>([]);
  const [engine, setEngine] = useState<PaperEngineStatus | null>(null);

  const [loading, setLoading] = useState(true);
  const [busy, setBusy] = useState<string | null>(null);
  const [error, setError] = useState<ParsedApiError | null>(null);
  const [notice, setNotice] = useState<string | null>(null);

  const [showCreate, setShowCreate] = useState(false);
  const [createCash, setCreateCash] = useState('100000');
  const [createName, setCreateName] = useState('');
  const [createId, setCreateId] = useState('');

  const [showSettings, setShowSettings] = useState(false);
  const [feeForm, setFeeForm] = useState({ commission: '0.025', stamp: '0.1', slippage: '5', queue: false });

  const [orderForm, setOrderForm] = useState<OrderForm>(EMPTY_ORDER);
  const [ruleForm, setRuleForm] = useState<RuleForm>(EMPTY_RULE);
  const [showRuleForm, setShowRuleForm] = useState(false);

  const [showArena, setShowArena] = useState(false);
  const [arenaForm, setArenaForm] = useState({ count: '3', cash: '100000', kind: 'rule', matchId: '', amount: '', prefix: 'arena' });

  const [confirmDelete, setConfirmDelete] = useState<string | null>(null);

  const refreshAccounts = useCallback(async () => {
    const data = await paperApi.listAccounts();
    setAccounts(data.accounts ?? []);
    if (data.accounts?.length && !data.accounts.some((a) => a.id === accountId)) {
      setAccountId(data.accounts[0].id);
    }
    return data.accounts ?? [];
  }, [accountId]);

  const loadAccount = useCallback(async (id: string) => {
    const [ov, od, tr, nv, st, rd, rl] = await Promise.all([
      paperApi.overview(id),
      paperApi.listOrders(id),
      paperApi.trades(id),
      paperApi.nav(id),
      paperApi.stats(id),
      paperApi.rounds(id),
      paperApi.listRules(id),
    ]);
    setOverview(ov);
    setOrders(od.orders ?? []);
    setTrades(tr.trades ?? []);
    setNav(nv.nav ?? []);
    setStats(st);
    setRounds(rd.rounds ?? []);
    setRules(rl.rules ?? []);
  }, []);

  const loadAll = useCallback(
    async (id?: string) => {
      setLoading(true);
      setError(null);
      try {
        const list = await paperApi.listAccounts();
        setAccounts(list.accounts ?? []);
        const effective = id ?? (list.accounts?.find((a) => a.id === accountId)?.id ?? list.accounts?.[0]?.id ?? DEFAULT_ACCOUNT);
        setAccountId(effective);
        if (list.accounts?.length) {
          await loadAccount(effective);
        } else {
          setOverview(null);
          setOrders([]);
          setTrades([]);
          setNav([]);
          setStats(null);
          setRounds([]);
          setRules([]);
        }
        const [cmp, eng] = await Promise.all([paperApi.compare(), paperApi.engineStatus()]);
        setCompare(cmp.accounts ?? []);
        setEngine(eng);
      } catch (err) {
        setError(getParsedApiError(err));
      } finally {
        setLoading(false);
      }
    },
    [accountId, loadAccount],
  );

  useEffect(() => {
    void loadAll();
    // 仅首屏加载一次，后续由账户切换/手动刷新驱动
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, []);

  const run = async (key: string, fn: () => Promise<void>) => {
    setBusy(key);
    setError(null);
    setNotice(null);
    try {
      await fn();
    } catch (err) {
      setError(getParsedApiError(err));
    } finally {
      setBusy(null);
    }
  };

  const switchAccount = async (id: string) => {
    setAccountId(id);
    await run('switch', async () => {
      await loadAccount(id);
      const [cmp, eng] = await Promise.all([paperApi.compare(), paperApi.engineStatus()]);
      setCompare(cmp.accounts ?? []);
      setEngine(eng);
    });
  };

  const createAccount = async () => {
    await run('create', async () => {
      const cash = Number(createCash);
      if (!Number.isFinite(cash) || cash <= 0) throw new Error('初始资金必须是正数');
      await paperApi.createAccount({
        initial_cash: cash,
        account_id: createId.trim() || undefined,
        name: createName.trim() || undefined,
      });
      setShowCreate(false);
      setCreateName('');
      setCreateId('');
      setNotice('账户已创建');
      await loadAll(createId.trim() || undefined);
    });
  };

  const deleteAccount = async (id: string) => {
    await run('delete', async () => {
      await paperApi.deleteAccount(id, true);
      setConfirmDelete(null);
      setNotice('账户已删除');
      await refreshAccounts();
      await loadAll();
    });
  };

  const toggleFreeze = async () => {
    if (!overview?.account_id) return;
    await run('freeze', async () => {
      const next = overview.status === 'active' ? 'frozen' : 'active';
      await paperApi.setStatus(overview.account_id as string, next);
      await loadAll(accountId);
      setNotice(next === 'frozen' ? '账户已冻结' : '账户已解冻');
    });
  };

  const saveSettings = async () => {
    await run('settings', async () => {
      await paperApi.updateSettings({
        account_id: accountId,
        commission_pct: Number(feeForm.commission) / 100,
        stamp_tax_pct: Number(feeForm.stamp) / 1000,
        slippage_bps: Number(feeForm.slippage),
        queue_limit_orders: feeForm.queue,
      });
      setShowSettings(false);
      setNotice('设置已保存');
      await loadAll(accountId);
    });
  };

  const submitOrder = async () => {
    await run('order', async () => {
      const symbol = orderForm.symbol.trim();
      if (!symbol) throw new Error('请填写股票代码');
      const ref = orderForm.refPrice ? Number(orderForm.refPrice) : undefined;
      const payload = {
        account_id: accountId,
        symbol,
        side: orderForm.side,
        order_type: orderForm.orderType,
        ref_price: ref && ref > 0 ? ref : undefined,
        asset_type: orderForm.assetType || undefined,
        ...(orderForm.sizeMode === 'qty'
          ? { qty: Number(orderForm.qty) }
          : { amount: Number(orderForm.amount) }),
      };
      await paperApi.createOrder(payload);
      setOrderForm((f) => ({ ...EMPTY_ORDER, symbol: f.symbol, side: f.side, refPrice: f.refPrice, orderType: f.orderType }));
      setNotice('委托已提交');
      await loadAccount(accountId);
    });
  };

  const cancelOrder = async (id: string) => {
    await run(`cancel:${id}`, async () => {
      await paperApi.cancelOrder(accountId, id);
      await loadAccount(accountId);
      setNotice('委托已撤销');
    });
  };

  const submitRule = async () => {
    await run('rule', async () => {
      if (!ruleForm.matchId.trim()) throw new Error('请填写告警规则 ID 或选股策略名');
      await paperApi.addRule({
        account_id: accountId,
        match_kind: ruleForm.kind,
        match_id: ruleForm.kind === 'rule' ? Number(ruleForm.matchId) : ruleForm.matchId.trim(),
        side: ruleForm.side,
        amount: ruleForm.amount ? Number(ruleForm.amount) : undefined,
        cooldown_days: Number(ruleForm.cooldown || 1),
        auto_sell_enabled: ruleForm.autoSell,
        auto_sell_profit_pct: Number(ruleForm.autoSellPct) / 100,
        allow_reentry: ruleForm.allowReentry,
      });
      setShowRuleForm(false);
      setRuleForm(EMPTY_RULE);
      setNotice('自动规则已创建');
      await loadAccount(accountId);
    });
  };

  const toggleRule = async (rule: PaperAutoRule) => {
    await run(`rule:${rule.id}`, async () => {
      await paperApi.updateRule(accountId, rule.id, { enabled: !rule.enabled });
      await loadAccount(accountId);
    });
  };

  const deleteRule = async (rule: PaperAutoRule) => {
    await run(`delrule:${rule.id}`, async () => {
      await paperApi.removeRule(accountId, rule.id);
      await loadAccount(accountId);
    });
  };

  const createArena = async () => {
    await run('arena', async () => {
      await paperApi.createArena({
        count: Number(arenaForm.count),
        initial_cash: Number(arenaForm.cash),
        match_kind: arenaForm.kind,
        match_id: arenaForm.kind === 'rule' ? Number(arenaForm.matchId) : arenaForm.matchId.trim(),
        amount: arenaForm.amount ? Number(arenaForm.amount) : undefined,
        name_prefix: arenaForm.prefix || 'arena',
      });
      setShowArena(false);
      setNotice('竞技场账户已创建');
      await loadAll();
    });
  };

  const engineTick = async () => {
    await run('tick', async () => {
      const res = await paperApi.engineTick();
      setNotice(`本轮撮合成交 ${res.fills} 笔`);
      await loadAccount(accountId);
      setEngine(await paperApi.engineStatus());
    });
  };

  const manualSettle = async () => {
    await run('settle', async () => {
      const res = await paperApi.settle(undefined, accountId);
      setNotice(`已结算 ${res.day}`);
      await loadAccount(accountId);
    });
  };

  const chartData = useMemo(() => {
    const initial = overview?.initial_cash ?? (nav[0]?.nav || 0);
    const base = nav.find((p) => p.benchmark_close)?.benchmark_close ?? 0;
    return nav.map((p) => ({
      date: p.date.slice(5),
      nav: initial ? ((p.nav / initial - 1) * 100).toFixed(2) : '0',
      benchmark: base && p.benchmark_close ? ((p.benchmark_close / base - 1) * 100).toFixed(2) : null,
    }));
  }, [nav, overview]);

  const holdings = overview?.holdings ?? [];
  const accountOptions = accounts.map((a) => ({ value: a.id, label: `${a.name}（${a.id}）` }));

  return (
    <AppPage>
      <PageHeader
        eyebrow="PAPER TRADING"
        title="模拟盘"
        description="虚拟资金 + 真实行情：盘中即时撮合、次日开盘/收盘委托、T+1、涨跌停顺延、盘后结算与回合统计，不接券商。"
        actions={
          <>
            <Button variant="secondary" size="sm" onClick={() => void loadAll(accountId)} isLoading={loading}>
              <RefreshCw className="mr-1 h-3.5 w-3.5" /> 刷新
            </Button>
            <Button variant="primary" size="sm" onClick={() => setShowCreate(true)}>
              <Plus className="mr-1 h-3.5 w-3.5" /> 新建账户
            </Button>
          </>
        }
      />

      {error ? <ApiErrorAlert error={error} className="mt-4" /> : null}
      {notice ? (
        <div className="mt-4 rounded-xl border border-cyan/25 bg-cyan/10 px-4 py-2 text-sm text-cyan">{notice}</div>
      ) : null}

      <div className="mt-4 flex flex-wrap items-end gap-3">
        <div className="w-64">
          <Select
            label="当前账户"
            value={accountId}
            options={accountOptions.length ? accountOptions : [{ value: DEFAULT_ACCOUNT, label: 'default' }]}
            onChange={(v) => void switchAccount(v)}
            disabled={!accounts.length}
          />
        </div>
        {overview?.initialized ? (
          <>
            <Badge variant={overview.status === 'active' ? 'success' : 'danger'}>
              {overview.status === 'active' ? '运行中' : '已冻结'}
            </Badge>
            {overview.estimating ? <Badge variant="warning">盘中估算价</Badge> : <Badge variant="default">收盘价口径</Badge>}
            <Button variant="secondary" size="sm" onClick={() => setShowSettings(true)}>费用设置</Button>
            <Button variant="secondary" size="sm" onClick={() => void toggleFreeze()}>
              {overview.status === 'active' ? '冻结' : '解冻'}
            </Button>
            <Button variant="danger-subtle" size="sm" onClick={() => setConfirmDelete(accountId)}>
              <Trash2 className="mr-1 h-3.5 w-3.5" /> 删除账户
            </Button>
            <Button variant="outline" size="sm" onClick={() => void manualSettle()}>手动结算</Button>
            <Button variant="outline" size="sm" onClick={() => void engineTick()}>立即撮合一轮</Button>
          </>
        ) : null}
        <div className="ml-auto text-xs text-secondary-text">
          引擎：{engine?.running ? '运行中' : '未运行'} · 交易时段：{engine?.session_active ? '是' : '否'}
          {engine?.last_settle_date ? ` · 最近结算 ${engine.last_settle_date}` : ''}
        </div>
      </div>

      {!accounts.length ? (
        <Card className="mt-6" padding="lg">
          <EmptyState
            title="还没有模拟账户"
            description="创建第一个账户后，模拟盘引擎会自动拉起：盘中撮合即时单、盘后结算净值。"
            action={
              <Button variant="primary" onClick={() => setShowCreate(true)}>
                <Wallet className="mr-1 h-4 w-4" /> 创建模拟账户
              </Button>
            }
          />
        </Card>
      ) : (
        <>
          <div className="mt-4 grid gap-3 sm:grid-cols-2 lg:grid-cols-5">
            {[
              { label: '总资产', value: money(overview?.total), tone: '' },
              { label: '可用现金', value: money(overview?.cash), tone: '' },
              { label: '持仓市值', value: money(overview?.market_value), tone: '' },
              { label: '总盈亏', value: signed(overview?.total_pnl), tone: pnlTone(overview?.total_pnl) },
              {
                label: '总收益率',
                value: overview?.initial_cash ? `${signed(((overview?.total ?? 0) / overview.initial_cash - 1) * 100)}%` : '--',
                tone: pnlTone((overview?.total ?? 0) - (overview?.initial_cash ?? 0)),
              },
            ].map((item) => (
              <Card key={item.label} padding="sm">
                <div className="text-xs text-secondary-text">{item.label}</div>
                <div className={`mt-1 text-lg font-semibold tabular-nums ${item.tone}`}>{item.value}</div>
              </Card>
            ))}
          </div>

          <Card className="mt-4" title="净值曲线（相对初始资金 %）" subtitle={`基准：000300.SH${overview?.estimating ? ' · 盘中估算值未入净值' : ''}`}>
            {chartData.length < 2 ? (
              <div className="py-10 text-center text-sm text-secondary-text">暂无净值数据：盘后结算后生成首个净值点</div>
            ) : (
              <div className="h-64">
                <ResponsiveContainer width="100%" height="100%">
                  <LineChart data={chartData} margin={{ top: 8, right: 12, bottom: 0, left: -8 }}>
                    <CartesianGrid strokeDasharray="3 3" stroke="var(--border)" opacity={0.35} />
                    <XAxis dataKey="date" tick={{ fontSize: 11 }} />
                    <YAxis tick={{ fontSize: 11 }} unit="%" width={44} />
                    <Tooltip formatter={(v: unknown) => `${v}%`} />
                    <Legend />
                    <Line type="monotone" dataKey="nav" name="账户" stroke="#22d3ee" strokeWidth={2} dot={false} />
                    <Line type="monotone" dataKey="benchmark" name="沪深300" stroke="#94a3b8" strokeWidth={1.5} dot={false} connectNulls />
                  </LineChart>
                </ResponsiveContainer>
              </div>
            )}
          </Card>

          <div className="mt-4 grid gap-4 lg:grid-cols-3">
            <Card className="lg:col-span-2" title="持仓" subtitle="T+1：当日买入次日才可卖">
              {holdings.length === 0 ? (
                <div className="py-8 text-center text-sm text-secondary-text">暂无持仓</div>
              ) : (
                <div className="overflow-x-auto">
                  <table className="w-full text-sm">
                    <thead className="text-xs text-secondary-text">
                      <tr>
                        <th className="py-2 text-left">代码</th>
                        <th className="py-2 text-right">数量</th>
                        <th className="py-2 text-right">可卖</th>
                        <th className="py-2 text-right">成本</th>
                        <th className="py-2 text-right">现价</th>
                        <th className="py-2 text-right">市值</th>
                        <th className="py-2 text-right">浮动盈亏</th>
                        <th className="py-2 text-right">操作</th>
                      </tr>
                    </thead>
                    <tbody>
                      {holdings.map((h) => (
                        <tr key={h.symbol} className="border-t border-border/40">
                          <td className="py-2 font-mono">{h.symbol}</td>
                          <td className="py-2 text-right tabular-nums">{h.qty}</td>
                          <td className="py-2 text-right tabular-nums">{h.available_qty}</td>
                          <td className="py-2 text-right tabular-nums">{h.avg_cost.toFixed(2)}</td>
                          <td className="py-2 text-right tabular-nums">{h.last_price.toFixed(2)}</td>
                          <td className="py-2 text-right tabular-nums">{money(h.market_value)}</td>
                          <td className={`py-2 text-right tabular-nums ${pnlTone(h.pnl)}`}>
                            {signed(h.pnl)}（{signed(h.pnl_pct)}%）
                          </td>
                          <td className="py-2 text-right">
                            <Button
                              variant="secondary"
                              size="xsm"
                              disabled={h.available_qty <= 0 || overview?.status !== 'active'}
                              onClick={() =>
                                setOrderForm({
                                  ...EMPTY_ORDER,
                                  symbol: h.symbol,
                                  side: 'sell',
                                  qty: String(h.available_qty),
                                  refPrice: h.last_price.toFixed(2),
                                  orderType: 'next_open',
                                })
                              }
                            >
                              卖出
                            </Button>
                          </td>
                        </tr>
                      ))}
                    </tbody>
                  </table>
                </div>
              )}
            </Card>

            <Card title="下单">
              <div className="space-y-3">
                <Input
                  label="代码"
                  placeholder="600519"
                  value={orderForm.symbol}
                  onChange={(e) => setOrderForm((f) => ({ ...f, symbol: e.target.value }))}
                />
                <div className="grid grid-cols-2 gap-2">
                  <Select
                    label="方向"
                    value={orderForm.side}
                    options={[{ value: 'buy', label: '买入' }, { value: 'sell', label: '卖出' }]}
                    onChange={(v) => setOrderForm((f) => ({ ...f, side: v as 'buy' | 'sell' }))}
                  />
                  <Select
                    label="委托方式"
                    value={orderForm.orderType}
                    options={[
                      { value: 'market', label: '即时' },
                      { value: 'next_open', label: '次日开盘' },
                      { value: 'close', label: '当日收盘' },
                    ]}
                    onChange={(v) => setOrderForm((f) => ({ ...f, orderType: v as OrderForm['orderType'] }))}
                  />
                </div>
                <div className="grid grid-cols-2 gap-2">
                  <Select
                    label="数量模式"
                    value={orderForm.sizeMode}
                    options={[{ value: 'qty', label: '按股数' }, { value: 'amount', label: '按金额' }]}
                    onChange={(v) => setOrderForm((f) => ({ ...f, sizeMode: v as 'qty' | 'amount' }))}
                  />
                  {orderForm.sizeMode === 'qty' ? (
                    <Input
                      label="股数（100 倍数）"
                      type="number"
                      step={100}
                      value={orderForm.qty}
                      onChange={(e) => setOrderForm((f) => ({ ...f, qty: e.target.value }))}
                    />
                  ) : (
                    <Input
                      label="金额（元）"
                      type="number"
                      value={orderForm.amount}
                      onChange={(e) => setOrderForm((f) => ({ ...f, amount: e.target.value }))}
                    />
                  )}
                </div>
                <div className="grid grid-cols-2 gap-2">
                  <Input
                    label="参考价（金额模式必填）"
                    type="number"
                    step="0.01"
                    value={orderForm.refPrice}
                    onChange={(e) => setOrderForm((f) => ({ ...f, refPrice: e.target.value }))}
                  />
                  <Select
                    label="资产类型"
                    value={orderForm.assetType || 'auto'}
                    options={[
                      { value: 'auto', label: '自动识别' },
                      { value: 'stock', label: '股票' },
                      { value: 'etf', label: 'ETF' },
                    ]}
                    onChange={(v) => setOrderForm((f) => ({ ...f, assetType: v === 'auto' ? '' : (v as 'stock' | 'etf') }))}
                  />
                </div>
                <Button variant="primary" size="sm" className="w-full" isLoading={busy === 'order'} onClick={() => void submitOrder()}>
                  提交委托
                </Button>
                <p className="text-xs text-secondary-text">
                  即时单只在盘中以监控快照价成交；ETF 即时单自动转次日开盘；下单即校验资金、T+1 可卖与持仓上限。
                </p>
              </div>
            </Card>
          </div>

          <Card
            className="mt-4"
            title="委托"
            subtitle={`共 ${orders.length} 笔 · 待成交 ${orders.filter((o) => o.status === 'pending').length}`}
          >
            {orders.length === 0 ? (
              <div className="py-6 text-center text-sm text-secondary-text">暂无委托</div>
            ) : (
              <div className="max-h-72 overflow-auto">
                <table className="w-full text-sm">
                  <thead className="sticky top-0 bg-card text-xs text-secondary-text">
                    <tr>
                      <th className="py-2 text-left">时间</th>
                      <th className="py-2 text-left">代码</th>
                      <th className="py-2 text-left">方向</th>
                      <th className="py-2 text-right">数量</th>
                      <th className="py-2 text-left">方式</th>
                      <th className="py-2 text-left">状态</th>
                      <th className="py-2 text-right">成交价</th>
                      <th className="py-2 text-left">来源</th>
                      <th className="py-2 text-left">备注</th>
                      <th className="py-2 text-right">操作</th>
                    </tr>
                  </thead>
                  <tbody>
                    {orders.map((o) => (
                      <tr key={o.id} className="border-t border-border/40">
                        <td className="py-2 text-xs text-secondary-text">{o.created_at?.replace('T', ' ').slice(5, 19)}</td>
                        <td className="py-2 font-mono">{o.symbol}</td>
                        <td className={`py-2 ${o.side === 'buy' ? 'text-price-up' : 'text-price-down'}`}>
                          {o.side === 'buy' ? '买入' : '卖出'}
                        </td>
                        <td className="py-2 text-right tabular-nums">{o.qty}</td>
                        <td className="py-2 text-xs">{ORDER_TYPE_LABELS[o.order_type] ?? o.order_type}</td>
                        <td className="py-2">
                          <Badge variant={ORDER_STATUS_BADGE[o.status] ?? 'default'} size="sm">
                            {ORDER_STATUS_LABELS[o.status] ?? o.status}
                          </Badge>
                        </td>
                        <td className="py-2 text-right tabular-nums">{o.fill_price ? o.fill_price.toFixed(2) : '--'}</td>
                        <td className="py-2 text-xs text-secondary-text">{o.source}</td>
                        <td className="py-2 text-xs text-secondary-text">{o.reason ?? ''}</td>
                        <td className="py-2 text-right">
                          {o.status === 'pending' ? (
                            <Button variant="ghost" size="xsm" isLoading={busy === `cancel:${o.id}`} onClick={() => void cancelOrder(o.id)}>
                              撤单
                            </Button>
                          ) : null}
                        </td>
                      </tr>
                    ))}
                  </tbody>
                </table>
              </div>
            )}
          </Card>

          <div className="mt-4 grid gap-4 lg:grid-cols-2">
            <Card title="统计" subtitle="FIFO 回合口径">
              {!stats ? (
                <div className="py-6 text-center text-sm text-secondary-text">暂无统计</div>
              ) : (
                <div className="grid grid-cols-2 gap-3 text-sm sm:grid-cols-3">
                  {[
                    ['回合数', String(stats.rounds)],
                    ['胜率', `${stats.win_rate}%`],
                    ['盈亏比', stats.profit_loss_ratio == null ? '--' : String(stats.profit_loss_ratio)],
                    ['平均持有（天）', String(stats.avg_holding_days)],
                    ['已实现盈亏', signed(stats.realized_pnl)],
                    ['最大回撤', stats.max_drawdown == null ? '--' : `${stats.max_drawdown}%`],
                  ].map(([k, v]) => (
                    <div key={k}>
                      <div className="text-xs text-secondary-text">{k}</div>
                      <div className="mt-0.5 font-medium tabular-nums">{v}</div>
                    </div>
                  ))}
                </div>
              )}
            </Card>

            <Card title="成交明细" subtitle={`共 ${trades.length} 条（含除权记录）`}>
              {trades.length === 0 ? (
                <div className="py-6 text-center text-sm text-secondary-text">暂无成交</div>
              ) : (
                <div className="max-h-64 overflow-auto">
                  <table className="w-full text-sm">
                    <thead className="sticky top-0 bg-card text-xs text-secondary-text">
                      <tr>
                        <th className="py-2 text-left">日期</th>
                        <th className="py-2 text-left">代码</th>
                        <th className="py-2 text-left">方向</th>
                        <th className="py-2 text-right">数量</th>
                        <th className="py-2 text-right">价格</th>
                        <th className="py-2 text-right">费用</th>
                      </tr>
                    </thead>
                    <tbody>
                      {trades.map((t) => (
                        <tr key={`${t.seq}-${t.order_id ?? t.date}`} className="border-t border-border/40">
                          <td className="py-1.5 text-xs text-secondary-text">{t.date}</td>
                          <td className="py-1.5 font-mono">{t.symbol}</td>
                          <td className="py-1.5">
                            {t.kind === 'corp_action'
                              ? `除权 ×${t.factor?.toFixed(4)}`
                              : t.side === 'buy'
                                ? '买入'
                                : '卖出'}
                          </td>
                          <td className="py-1.5 text-right tabular-nums">{t.kind === 'corp_action' ? '--' : t.qty}</td>
                          <td className="py-1.5 text-right tabular-nums">{t.kind === 'corp_action' ? '--' : t.price.toFixed(2)}</td>
                          <td className="py-1.5 text-right tabular-nums">{t.kind === 'corp_action' ? '--' : money(t.fee)}</td>
                        </tr>
                      ))}
                    </tbody>
                  </table>
                </div>
              )}
            </Card>
          </div>

          <Card className="mt-4" title="FIFO 回合明细">
            {rounds.length === 0 ? (
              <div className="py-6 text-center text-sm text-secondary-text">还没有平仓回合</div>
            ) : (
              <div className="max-h-64 overflow-auto">
                <table className="w-full text-sm">
                  <thead className="sticky top-0 bg-card text-xs text-secondary-text">
                    <tr>
                      <th className="py-2 text-left">代码</th>
                      <th className="py-2 text-left">开仓</th>
                      <th className="py-2 text-left">平仓</th>
                      <th className="py-2 text-right">数量</th>
                      <th className="py-2 text-right">盈亏</th>
                      <th className="py-2 text-right">收益率</th>
                      <th className="py-2 text-right">持有天数</th>
                    </tr>
                  </thead>
                  <tbody>
                    {rounds.map((r, idx) => (
                      <tr key={`${r.symbol}-${r.open_date}-${idx}`} className="border-t border-border/40">
                        <td className="py-1.5 font-mono">{r.symbol}</td>
                        <td className="py-1.5 text-xs">{r.open_date}</td>
                        <td className="py-1.5 text-xs">{r.close_date}</td>
                        <td className="py-1.5 text-right tabular-nums">{r.qty}</td>
                        <td className={`py-1.5 text-right tabular-nums ${pnlTone(r.pnl)}`}>{signed(r.pnl)}</td>
                        <td className={`py-1.5 text-right tabular-nums ${pnlTone(r.pnl_pct)}`}>{signed(r.pnl_pct, '%')}</td>
                        <td className="py-1.5 text-right tabular-nums">{r.holding_days}</td>
                      </tr>
                    ))}
                  </tbody>
                </table>
              </div>
            )}
          </Card>

          <Card
            className="mt-4"
            title="自动跟单"
            subtitle="告警规则触发 → 次日开盘买入；选股策略新入选 → 次日开盘买入"
          >
            <div className="mb-3 flex justify-end">
              <Button variant="primary" size="sm" onClick={() => setShowRuleForm((v) => !v)}>
                <Plus className="mr-1 h-3.5 w-3.5" /> 新建规则
              </Button>
            </div>
            {showRuleForm ? (
              <div className="mb-4 grid gap-2 rounded-xl border border-border/50 p-3 sm:grid-cols-2 lg:grid-cols-4">
                <Select
                  label="跟单来源"
                  value={ruleForm.kind}
                  options={[
                    { value: 'rule', label: '告警规则' },
                    { value: 'strategy', label: '选股策略' },
                  ]}
                  onChange={(v) => setRuleForm((f) => ({ ...f, kind: v as 'rule' | 'strategy' }))}
                />
                <Input
                  label={ruleForm.kind === 'rule' ? '告警规则 ID' : '选股策略标识'}
                  value={ruleForm.matchId}
                  placeholder={ruleForm.kind === 'rule' ? '例如 12' : '例如 screening_default'}
                  onChange={(e) => setRuleForm((f) => ({ ...f, matchId: e.target.value }))}
                />
                <Select
                  label="方向"
                  value={ruleForm.side}
                  options={[
                    { value: 'buy', label: '买入' },
                    { value: 'sell', label: '卖出' },
                  ]}
                  onChange={(v) => setRuleForm((f) => ({ ...f, side: v as 'buy' | 'sell' }))}
                />
                <Input
                  label="单次金额（空=现金 10%）"
                  type="number"
                  value={ruleForm.amount}
                  onChange={(e) => setRuleForm((f) => ({ ...f, amount: e.target.value }))}
                />
                <Input
                  label="冷却（天）"
                  type="number"
                  value={ruleForm.cooldown}
                  onChange={(e) => setRuleForm((f) => ({ ...f, cooldown: e.target.value }))}
                />
                <Input
                  label="止盈阈值（%）"
                  type="number"
                  value={ruleForm.autoSellPct}
                  onChange={(e) => setRuleForm((f) => ({ ...f, autoSellPct: e.target.value }))}
                />
                <label className="flex items-center gap-2 text-sm">
                  <input
                    type="checkbox"
                    checked={ruleForm.autoSell}
                    onChange={(e) => setRuleForm((f) => ({ ...f, autoSell: e.target.checked }))}
                  />
                  浮盈达标挂次日开盘卖出
                </label>
                <label className="flex items-center gap-2 text-sm">
                  <input
                    type="checkbox"
                    checked={ruleForm.allowReentry}
                    onChange={(e) => setRuleForm((f) => ({ ...f, allowReentry: e.target.checked }))}
                  />
                  已持仓允许再买
                </label>
                <div className="sm:col-span-2 lg:col-span-4">
                  <Button variant="primary" size="sm" isLoading={busy === 'rule'} onClick={() => void submitRule()}>
                    保存规则
                  </Button>
                </div>
              </div>
            ) : null}

            {rules.length === 0 ? (
              <div className="py-6 text-center text-sm text-secondary-text">暂无自动规则</div>
            ) : (
              <div className="overflow-x-auto">
                <table className="w-full text-sm">
                  <thead className="text-xs text-secondary-text">
                    <tr>
                      <th className="py-2 text-left">来源</th>
                      <th className="py-2 text-left">匹配对象</th>
                      <th className="py-2 text-left">方向</th>
                      <th className="py-2 text-right">金额</th>
                      <th className="py-2 text-right">冷却</th>
                      <th className="py-2 text-left">止盈</th>
                      <th className="py-2 text-left">状态</th>
                      <th className="py-2 text-right">操作</th>
                    </tr>
                  </thead>
                  <tbody>
                    {rules.map((r) => (
                      <tr key={r.id} className="border-t border-border/40">
                        <td className="py-2">{r.kind === 'rule' ? '告警规则' : '选股策略'}</td>
                        <td className="py-2 font-mono">{String(r.match_id)}</td>
                        <td className="py-2">{r.side === 'buy' ? '买入' : '卖出'}</td>
                        <td className="py-2 text-right tabular-nums">{r.amount == null ? '现金10%' : money(r.amount)}</td>
                        <td className="py-2 text-right tabular-nums">{r.cooldown_days} 天</td>
                        <td className="py-2 text-xs">
                          {r.auto_sell_enabled ? `浮盈 ${(r.auto_sell_profit_pct * 100).toFixed(0)}%` : '--'}
                        </td>
                        <td className="py-2">
                          <Badge variant={r.enabled ? 'success' : 'default'} size="sm">
                            {r.enabled ? '启用' : '停用'}
                          </Badge>
                        </td>
                        <td className="py-2 text-right">
                          <Button variant="ghost" size="xsm" onClick={() => void toggleRule(r)}>
                            {r.enabled ? '停用' : '启用'}
                          </Button>
                          <Button variant="ghost" size="xsm" onClick={() => void deleteRule(r)}>
                            删除
                          </Button>
                        </td>
                      </tr>
                    ))}
                  </tbody>
                </table>
              </div>
            )}
          </Card>

          <Card
            className="mt-4"
            title="账户对比（竞技场）"
            subtitle="同本金不同策略/费率横向对比"
          >
            <div className="mb-3 flex justify-end">
              <Button variant="secondary" size="sm" onClick={() => setShowArena((v) => !v)}>
                批量建账户
              </Button>
            </div>
            {showArena ? (
              <div className="mb-4 grid gap-2 rounded-xl border border-border/50 p-3 sm:grid-cols-3 lg:grid-cols-6">
                <Input label="数量(2-20)" type="number" value={arenaForm.count} onChange={(e) => setArenaForm((f) => ({ ...f, count: e.target.value }))} />
                <Input label="初始资金" type="number" value={arenaForm.cash} onChange={(e) => setArenaForm((f) => ({ ...f, cash: e.target.value }))} />
                <Select
                  label="跟单来源"
                  value={arenaForm.kind}
                  options={[
                    { value: 'rule', label: '告警规则' },
                    { value: 'strategy', label: '选股策略' },
                  ]}
                  onChange={(v) => setArenaForm((f) => ({ ...f, kind: v }))}
                />
                <Input label="匹配 ID" value={arenaForm.matchId} onChange={(e) => setArenaForm((f) => ({ ...f, matchId: e.target.value }))} />
                <Input label="单次金额" type="number" value={arenaForm.amount} onChange={(e) => setArenaForm((f) => ({ ...f, amount: e.target.value }))} />
                <div className="flex items-end">
                  <Button variant="primary" size="sm" className="w-full" isLoading={busy === 'arena'} onClick={() => void createArena()}>
                    创建
                  </Button>
                </div>
              </div>
            ) : null}

            {compare.length === 0 ? (
              <div className="py-6 text-center text-sm text-secondary-text">暂无账户</div>
            ) : (
              <div className="overflow-x-auto">
                <table className="w-full text-sm">
                  <thead className="text-xs text-secondary-text">
                    <tr>
                      <th className="py-2 text-left">账户</th>
                      <th className="py-2 text-right">总资产</th>
                      <th className="py-2 text-right">收益率</th>
                      <th className="py-2 text-right">回合</th>
                      <th className="py-2 text-right">胜率</th>
                      <th className="py-2 text-right">盈亏比</th>
                      <th className="py-2 text-right">最大回撤</th>
                      <th className="py-2 text-right">持仓数</th>
                      <th className="py-2 text-right">规则</th>
                      <th className="py-2 text-left">最近净值</th>
                    </tr>
                  </thead>
                  <tbody>
                    {compare.map((row) => (
                      <tr
                        key={row.account_id}
                        className={`cursor-pointer border-t border-border/40 ${row.account_id === accountId ? 'bg-elevated/40' : ''}`}
                        onClick={() => void switchAccount(row.account_id)}
                      >
                        <td className="py-2">
                          {row.name}
                          <span className="ml-1 text-xs text-secondary-text">{row.account_id}</span>
                        </td>
                        <td className="py-2 text-right tabular-nums">{money(row.total)}</td>
                        <td className={`py-2 text-right tabular-nums ${pnlTone(row.pnl_pct)}`}>{signed(row.pnl_pct, '%')}</td>
                        <td className="py-2 text-right tabular-nums">{row.rounds}</td>
                        <td className="py-2 text-right tabular-nums">{row.win_rate}%</td>
                        <td className="py-2 text-right tabular-nums">{row.profit_loss_ratio ?? '--'}</td>
                        <td className="py-2 text-right tabular-nums">{row.max_drawdown == null ? '--' : `${row.max_drawdown}%`}</td>
                        <td className="py-2 text-right tabular-nums">{row.holdings_count}</td>
                        <td className="py-2 text-right tabular-nums">{row.auto_rules}</td>
                        <td className="py-2 text-xs text-secondary-text">{row.last_nav_date ?? '--'}</td>
                      </tr>
                    ))}
                  </tbody>
                </table>
              </div>
            )}
          </Card>
        </>
      )}

      {showCreate ? (
        <div className="fixed inset-0 z-50 flex items-center justify-center bg-black/60 p-4">
          <Card className="w-full max-w-md" title="新建模拟账户">
            <div className="space-y-3">
              <Input label="初始资金（元）" type="number" value={createCash} onChange={(e) => setCreateCash(e.target.value)} />
              <Input label="账户名" value={createName} placeholder="例如 主策略" onChange={(e) => setCreateName(e.target.value)} />
              <Input
                label="账户 ID（可选，英文/数字/_-）"
                value={createId}
                placeholder="留空则使用 default"
                onChange={(e) => setCreateId(e.target.value)}
              />
              <div className="flex justify-end gap-2 pt-2">
                <Button variant="secondary" size="sm" onClick={() => setShowCreate(false)}>取消</Button>
                <Button variant="primary" size="sm" isLoading={busy === 'create'} onClick={() => void createAccount()}>创建</Button>
              </div>
            </div>
          </Card>
        </div>
      ) : null}

      {showSettings ? (
        <div className="fixed inset-0 z-50 flex items-center justify-center bg-black/60 p-4">
          <Card className="w-full max-w-md" title="费用与排队设置">
            <div className="space-y-3">
              <Input label="佣金（%，双边，万2.5=0.025）" type="number" value={feeForm.commission} onChange={(e) => setFeeForm((f) => ({ ...f, commission: e.target.value }))} />
              <Input label="印花税（‰，仅卖出，千1=0.1）" type="number" value={feeForm.stamp} onChange={(e) => setFeeForm((f) => ({ ...f, stamp: e.target.value }))} />
              <Input label="滑点（bps）" type="number" value={feeForm.slippage} onChange={(e) => setFeeForm((f) => ({ ...f, slippage: e.target.value }))} />
              <label className="flex items-center gap-2 text-sm">
                <input type="checkbox" checked={feeForm.queue} onChange={(e) => setFeeForm((f) => ({ ...f, queue: e.target.checked }))} />
                涨跌停/资金不足时排队顺延（最多 3 个交易日）
              </label>
              <div className="flex justify-end gap-2 pt-2">
                <Button variant="secondary" size="sm" onClick={() => setShowSettings(false)}>取消</Button>
                <Button variant="primary" size="sm" isLoading={busy === 'settings'} onClick={() => void saveSettings()}>保存</Button>
              </div>
            </div>
          </Card>
        </div>
      ) : null}

      <ConfirmDialog
        isOpen={confirmDelete !== null}
        title="删除模拟账户"
        message={`将永久删除账户 ${confirmDelete ?? ''} 的委托、成交台账与净值（不可恢复）。`}
        confirmText="删除"
        isDanger
        confirmDisabled={busy === 'delete'}
        onConfirm={() => confirmDelete && void deleteAccount(confirmDelete)}
        onCancel={() => setConfirmDelete(null)}
      />

      {overview?.initialized ? (
        <div className="mt-4 flex items-center gap-2 text-xs text-secondary-text">
          <Activity className="h-3.5 w-3.5" />
          数据目录：<code>data/paper/accounts/{accountId}</code>；成交台账 fills.jsonl 为唯一事实源，持仓/净值可重放。
        </div>
      ) : null}
    </AppPage>
  );
};

export default PaperPage;
