# DSA 回测参数与策略调优（2026-12-02）

## 1. 现状与问题

DSA 有两条互不相同的回测链路：

| 链路 | 入口 | 用途 | 原参数问题 |
| --- | --- | --- | --- |
| AI 建议事后评估 | `POST /api/v1/backtest/run`、`BacktestEngine` | 把历史分析建议与后续 1/3/5/10 日走势对比 | 样本门槛、评估窗口写死在 env，默认 10 日对短线建议偏长；中性带 2% 对 1–3 日窗口偏宽 |
| 可执行策略回测 | `POST /api/v1/backtest/portfolio/run-from-db`、`PortfolioBacktestEngine` | 日线撮合：T+1、涨跌停、整手、费用、FIFO | 只有 buy&hold 与 MA5/20；佣金 0.03%、印花税 0.1% 已过时；walk-forward 120/40/40、最少 1 笔、按累计收益排序，短窗口与单笔样本容易过拟合 |

TSP 的可借鉴点：walk-forward 以年度训练 + 季度样本外、按风险调整收益排序、拒绝退化目标（胜率/交易数）、样本外交易数不足的折叠直接跳过；DSA 的低换手单标的策略不能照搬 TSP 的 `min_trades=10`，否则所有折叠都会被跳过。

## 2. 本地面板扫描结论

数据：`stock_analysis.db/stock_daily`，14 只单一复权口径标的，2021-06-09 → 2026-12-02，`cn_2023` 费用，100% 初始资金，无杠杆。

| 策略 | 平均收益 | 中位收益 | 正收益占比 | 平均最大回撤 | 平均交易数 | 平均胜率 |
| --- | ---: | ---: | ---: | ---: | ---: | ---: |
| 买入持有 | +5.4% | +15.8% | 57.1% | 58.0% | 0.9 | — |
| MA5/20（旧默认） | -3.6% | -14.7% | 50.0% | 52.1% | 71.6 | 30.0% |
| MA20/120 | -0.8% | +1.0% | 57.1% | 48.6% | 12.3 | 34.2% |
| MA20/120 + 200 日趋势 | **+15.5%** | **+3.5%** | 50.0% | **38.1%** | **7.9** | 35.9% |
| RSI(14) 30/70 | +15.0% | **+12.9%** | **57.1%** | 53.8% | 29.3 | **58.4%** |

结论：
- 短均线在 A 股噪声与费用下被反复打脸，MA5/20 平均 71.6 笔交易仍亏钱，不能作为默认。
- `ma_trend` 的回撤最低、换手最低，适合作为默认趋势策略；`rsi_reversion` 胜率与中位收益最好，但回撤大，适合震荡市备选，不宜作为默认。
- 固定止损对趋势策略是双刃剑：8% 止损把平均回撤从 37% 降到 33%，但中位收益从 7.0% 降到 3.7%；5% 止损显著恶化。对 RSI 回归策略，5–15% 止损全部显著恶化。因此默认关闭固定止损，只在页面上按策略试验。

## 3. 已落地改动

### 策略与参数
- 新增 `ma_trend`：MA20/120 金叉，且收盘价在 200 日均线之上才买入。
- 新增 `rsi_reversion`：RSI(14) ≤30 买入、≥70 卖出。
- `ma_cross` 默认从 5/20 改为 20/120。
- 新增收盘触发、次日开盘成交的 `stop_loss_pct` / `take_profit_pct` / `max_holding_days`，0 为关闭；结果中返回 `risk_exit_counts`。
- 回测摘要新增 `sortino_ratio`、`calmar_ratio`、`profit_factor`，用于风险调整排序。

### 费用
- 新增费用档 `cn_2023`（默认）：佣金 0.025% + 5 元最低、卖出印花税 0.05%、过户费 0.001%。
- `cn_conservative`：佣金 0.03%、印花税 0.1%，用于 2023-08-28 之前的历史区间。
- `zero`：仅研究对照。

### Walk-forward
- 默认 252 训练 / 126 样本外 / 126 步长，最少 1 笔样本外交易；目标 `calmar_ratio`。
- 支持 `sharpe_ratio`、`sortino_ratio`、`cagr_pct`、`total_return_pct`、`max_drawdown_pct`（自动取最小）、`profit_factor`。
- 拒绝以胜率、交易数、平均单笔盈亏作为排序目标；样本外交易数不足的折叠跳过，不按 0 收益计入。
- 参数网格按策略自动展开，warmup 按策略真实所需窗口计算，避免 200 日趋势策略在样本外偷偷使用训练段数据。

### API / WebUI
- 新增 `GET /api/v1/backtest/portfolio/strategies`：策略、参数边界、费用档、目标与 walk-forward 默认值。
- WebUI 回测卡片支持 4 个策略、动态参数、费用档、止损/止盈与 walk-forward 目标。
- 新增配置项（`.env` 与设置页）：`BACKTEST_MIN_COMPLETED_SAMPLES`、`BACKTEST_MIN_DISTINCT_TRADE_DATES`、`PORTFOLIO_BACKTEST_*`。

## 4. 推荐配置

```dotenv
BACKTEST_MIN_COMPLETED_SAMPLES=30
BACKTEST_MIN_DISTINCT_TRADE_DATES=5
PORTFOLIO_BACKTEST_STRATEGY=ma_trend
PORTFOLIO_BACKTEST_INITIAL_CASH=100000
PORTFOLIO_BACKTEST_COST_PROFILE=cn_2023
PORTFOLIO_BACKTEST_STOP_LOSS_PCT=0
PORTFOLIO_BACKTEST_TAKE_PROFIT_PCT=0
PORTFOLIO_BACKTEST_MAX_HOLDING_DAYS=0
PORTFOLIO_BACKTEST_WF_TRAIN_DAYS=252
PORTFOLIO_BACKTEST_WF_TEST_DAYS=126
PORTFOLIO_BACKTEST_WF_STEP_DAYS=126
PORTFOLIO_BACKTEST_WF_MIN_TRADES_OOS=1
PORTFOLIO_BACKTEST_WF_OBJECTIVE=calmar_ratio
```

策略选择建议：
- 默认趋势：`ma_trend`，20/120/200。
- 震荡备选：`rsi_reversion`，14/30/70；必须同时看最大回撤，不只看胜率。
- 跨 2023-08-28 的长区间：分段用 `cn_conservative` 与 `cn_2023`，不要用单一费率覆盖 5 年。

## 5. 验证

- `python -m pytest tests/test_portfolio_backtest.py tests/test_portfolio_backtest_tuning.py tests/test_portfolio_walkforward_guardian.py tests/test_portfolio_api.py tests/test_config_registry.py -q`：125 passed。
- 前端 `npm run build`：成功；`BacktestPage` + `settingsHelp` 单测 25 passed。
- 真实接口 `000338`，2021-06-09 → 2026-12-02，`ma_trend`：总收益 40.97%，Calmar 0.162，最大回撤 41.55%，6 笔成交，盈亏比 3.12。
- 同区间 walk-forward（252/126/126，calmar，最少 1 笔）：13 个计划折叠，4 个有效，9 个因样本外无交易跳过；样本外复利 -2.70%，一致性 0.25。
  - 这组数字说明单票 40% 的区间收益并不稳健，walk-forward 的作用正是把这种“单区间好看、样本外失效”暴露出来。

## 6. 限制

- 仍是日线、收盘决策、次日开盘成交；止损/止盈无法消除跳空，实际成交可能更差。
- 单标的回测不能代表组合；没有组合层资金分配、相关性约束。
- 本地面板仅 14 只单一复权口径标的，结论对标的池敏感；新增标的后应重跑，而不是沿用默认。
- 费率按当前档位统一，未按券商、历史生效日期、科创板/北交所差异逐笔区分。
