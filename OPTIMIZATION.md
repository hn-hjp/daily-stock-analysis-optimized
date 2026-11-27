# DSA 二次开发优化记录

> 本文件记录 `hn-hjp/daily-stock-analysis-optimized` 相对上游 `ZhuLinsen/daily_stock_analysis` 的全部代码改动、分批依据、验证结果与清理口径。改动以**可维护性重构、启动与网络性能、认证安全加固**为主，另含持仓组合功能增强。

| 项 | 值 |
|---|---|
| 上游仓库 | <https://github.com/ZhuLinsen/daily_stock_analysis> |
| 上游快照 | `C:/dsa/repo.zip` 中 `daily_stock_analysis-main/`，main 分支，2026-11-25 下载，1498 条目 / 1339 文件 |
| 本地部署根 | `C:/dsa/app`（由上述 zip 解压，无 git 历史） |
| 优化时间 | 2026-11-26 ~ 2026-11-27 |
| 目标仓库 | <https://github.com/hn-hjp/daily-stock-analysis-optimized>（公开） |
| 基线可靠性 | 上游 zip 中的 `LICENSE` 与本地字节完全一致；本地为上游超集，无上游文件缺失 |
| 差异补丁 | `patches/upstream-to-optimized.diff`（统一 diff，CRLF 已规范化为 LF） |

---

## 1. 改动规模

| 指标 | 数值 |
|---|---|
| 纳入发布的文件 | **1352** |
| 发布体积 | **99.2 MB** |
| 与上游逐字节一致 | **1281** |
| 修改文件 | **58** |
| 新增文件 | **13** |
| 上游存在但未纳入发布 | **0** |
| 净代码行变化 | **-3508 行**（`+1408` / `-4916`，仅统计有文本 diff 的修改文件） |
| 补丁大小 | 573,644 字节（71 个标准 `diff --git` 段） |

> 说明：`-4916` 主要来自 `src/core/config_registry.py` 单文件精简（见 §3.1）；新增的 8 个 `config_schema` 模块合计 3618 行未计入上表的 `+` 统计（它们是新增文件，以整文件形式存在）。因此"净减 3508 行"是**补丁内修改文件的行数差**，不代表项目总代码量减少。

---

## 2. 分批依据

优化过程按批次进行，依据来自部署目录留下的 `.bak_*` 备份文件与 `C:/Users/hjp52/AppData/Local/Temp/dsa_*.py` 临时脚本（共 105 个）。

| 批次 | 备份文件数 | 主要目标 | 代表文件 |
|---|---|---|---|
| `batch1` | 7 | 延迟导入，削减 API 路由启动时的 eager import | `api/v1/endpoints/__init__.py`（-32）、`api/v1/router.py`、`data_provider/akshare_fetcher.py`、`efinance_fetcher.py`、`tencent_fetcher.py`、`tushare_fetcher.py`、`src/search_service.py` |
| `batch1b` | 4 | 依赖注入与导入链收束 | `api/deps.py`、`src/agent/llm_adapter.py`、`src/analyzer.py`、`src/services/system_config_service.py` |
| `batch2` | 24 | 共享 HTTP 连接池、导入耗时基准、运行时配置调优 | `data_provider/base.py`、`http_session.py`（新增）、`akshare_fetcher.py`、`market_sentiment.py`、`tickplus_fetcher.py`、`src/config.py`、多个 `src/services/*.py` |
| `batch3` | 无 `.bak` 标签（11 个临时脚本） | 认证与传输安全加固、TLS/HTTPS 探测 | `src/auth.py`、`.env` 开关、`/api/v1/health` 探测 |
| `batch4` | 21 | 配置注册表拆分、一致性护栏、文档补齐 | `src/core/config_registry.py`、`src/core/config_schema/*`、`scripts/check_config_drift.py`、`.env.example`、`src/services/system_config_service.py` |

> 批次名取自备份文件命名，**并非严格时间序**：`batch2` 备份时间戳为 10:42，早于 `batch1` 的 14:26。因此本记录按批次标签与改动主题归类，不按时间戳排序。

---

## 3. 主要改动明细

### 3.1 配置体系拆分（最大改动）

上游 `src/core/config_registry.py` 为 **5480 行**的单体文件；优化后精简为 **803 行**，字段定义按域拆到新增的 `src/core/config_schema/`：

| 模块 | 行数 |
|---|---|
| `__init__.py` | 24 |
| `base.py` | 51 |
| `backtest.py` | 94 |
| `agent.py` | 508 |
| `data_source.py` | 527 |
| `ai_model.py` | 735 |
| `system.py` | 481 |
| `notification.py` | 1198 |
| **合计** | **3618** |

配套护栏：

- 新增 `scripts/check_config_drift.py`：交叉校验注册字段是否都已写入 `.env.example`、是否仍在源码中被引用（防止字段漂移与孤儿字段）。
- 新增 `tests/test_config_schema_drift.py`：把同样的检查固化为 CI 可执行的单元测试（含重复键、元数据完整性检查）。
- `.env.example` 补齐 **64 行**：把 `config_registry` 已注册、但此前未文档化的字段（如 `AGENT_DEEP_RESEARCH_BUDGET`、`ANTHROPIC_MAX_TOKENS`、`GEMINI_MODEL_FALLBACK`、`OPENAI_API_KEYS`、`PYTDX_SERVERS` 等）以注释形式补入，仅作文档，不改变默认值。

**一致性验证（已实际执行）**：用部署环境的虚拟环境加载发布目录代码，将 `_FIELD_DEFINITIONS` 与 `build_schema_response()` 序列化后，与拆分前快照 `C:/dsa/_b4_defs_before.json`、`_b4_schema_before.json` 比对，结果均为 `True`；注册字段 **198** 个、分类 **8** 个，与拆分前一致。对应脚本 `dsa_b4_verify.py`。

### 3.2 HTTP 连接复用

新增 `data_provider/http_session.py`（277 行），提供进程级唯一的 `requests.Session`：

- `get_shared_session()` / `reset_shared_session()` / `_RequestsCompat` 兼容层，使各 fetcher 只需把 `requests.get(...)` 换成 `get_shared_session().get(...)`，`headers/timeout/verify` 语义不变。
- 背景（代码注释原文）：各 fetcher 过去每次抓取都新建 TCP 连接并重做 TLS 握手，一轮 15 只股票的行情/日线/新闻抓取会产生上百次握手，在 RTT 20–40 ms 链路上累计浪费数秒到十几秒。
- 统一重试仅覆盖连接层可重试情况（502/503/504、连接重置），**不重试 4xx**（业务错误如 403 配额不足交给上层降级）；明确禁止设置 `verify=False`，保留证书校验。
- 多个 `data_provider/*_fetcher.py` 与 `src/services/*.py` 改为引用该兼容层（batch2 的 `dsa_b2_patch2.py` 等脚本批量替换）。

### 3.3 启动与导入优化

- batch1：`api/v1/endpoints/__init__.py` 删除 32 行 eager import，改为按需导入；`api/v1/router.py` 同步调整。
- batch1b：`api/deps.py`、`src/agent/llm_adapter.py`、`src/analyzer.py`、`system_config_service.py` 收束导入链。
- batch2 附带 `dsa_b2_impbench.py` 等基准脚本，测量 `import api.app`、`import data_provider.base` 的耗时，用于验证导入优化效果。

### 3.4 认证与传输安全

- `src/auth.py`（`+110 / -27`）：口令哈希迭代数 `PBKDF2_ITERATIONS` 由 `100_000` 提升到 **`600_000`**（依据 OWASP 2023 对 SHA-256 类口令哈希的建议）；新增 `PBKDF2_LEGACY_ITERATIONS = 100_000` 与 `_HASH_PREFIX = "pbkdf2_sha256"`，使旧数据在登录时**透明升级**，不强制重置密码。
- `.env` 运行开关（本机配置，未发布）：`ADMIN_AUTH_ENABLED`、`GUARD_ENABLED`、`TRUST_X_FORWARDED_FOR`、`ADMIN_SESSION_MAX_AGE_HOURS` 等。
- batch3 脚本包含 `https://127.0.0.1:8443` / `localhost:8443` 的 TLS 探测、gzip 与 health 端点响应测量，用于确认 HTTPS 部署下的可用性与压缩行为。

### 3.5 数据源与行情获取

- `data_provider/akshare_fetcher.py` 是改动最大的数据源文件（`+203 / -3`）。
- `base.py`、`market_sentiment.py`、`tencent_fetcher.py`、`futu_fetcher.py`、`tickflow_fetcher.py`、`longbridge_fetcher.py`、`yfinance_fundamental_adapter.py` 等做小幅适配。
- 运行时配置调优（`dsa_b2_env.py` 等）：`REALTIME_SOURCE_PRIORITY=tencent,akshare_sina`、`EFINANCE_CALL_TIMEOUT=8`、`ENABLE_EASTMONEY_PATCH=false`，以及 `TENCENT/AKSHARE/EFINANCE_PRIORITY` 优先级开关。

### 3.6 持仓组合（功能增强）

| 文件 | 变化 |
|---|---|
| `src/services/portfolio_import_service.py` | 新增 `+266` |
| `api/v1/endpoints/portfolio.py` | 新增 `+85` |
| `api/v1/schemas/portfolio.py` | `+38 / -1` |
| `apps/dsa-web/src/pages/PortfolioPage.tsx` | `+168 / -10` |
| `apps/dsa-web/src/api/portfolio.ts` | `+37 / -1` |
| `apps/dsa-web/src/types/portfolio.ts` | 新增 `+36` |
| `tests/test_portfolio_pr2.py` | `+33` |
| `tests/test_position_snapshot_import.py` | 新增文件 |
| `apps/dsa-web/src/pages/__tests__/PortfolioPage.test.tsx` | `+7` |

### 3.7 LLM、搜索与通知

- `src/agent/llm_adapter.py`（`+56 / -12`）、`src/search_service.py`（`+104 / -10`）、`src/llm/local_cli_backend.py`、`src/llm/usage.py`、`src/notification_sender/email_sender.py` 等适配与健壮性调整。
- `src/services/screening_service.py`、`screening/daily.py`、`screening/snapshot.py` 等接入共享会话与配置拆分后的字段。

### 3.8 依赖锁定与构建产物

- 新增 `requirements.lock`：`pip freeze` 全量快照（Python 3.12.16 / Windows x64，2026-11-27），用于 `pip install -r requirements.lock` 精确复现环境；`requirements.txt` 仍只声明直接依赖。
- 本地 `static/` 下 51 个前端构建产物**未纳入版本控制**：上游 `.gitignore` 已明确忽略 `static/`，按上游约定由前端 `npm run build` 生成；本仓库已包含全部前端源码改动（`apps/dsa-web/src/`）。

### 3.9 测试

- 新增：`tests/test_config_schema_drift.py`、`tests/test_position_snapshot_import.py`。
- 修改：`tests/test_portfolio_pr2.py`、前端 `PortfolioPage.test.tsx`、`tests/test_config_env_compat.py` 等（部分文件在本机留有 `.bak_batch2_*` 备份，最终状态以发布版本为准）。

---

## 4. 验证结果（如实记录）

全量 pytest 在部署环境执行，三次记录如下：

| 日志 | passed | failed | skipped | warnings | 耗时 |
|---|---|---|---|---|---|
| `pytest_batch2.log`（batch2 后） | 9185 | 113 | 25 | 324 | 2058.14 s |
| `pytest_b4.out.log`（batch4 后） | 9188 | 115 | 24 | 324 | 2209.76 s |
| `pytest_final.out.log`（最终） | **9189** | **114** | **24** | **324** | 2187.04 s |

失败用例集中在 `test_system_config_service.py`、`test_system_config_api.py`、`test_usage_api.py`、`test_tw_institutional_network.py` 等，另有 `test_tpex_live_columns_and_fetcher_match_raw` 这类依赖实时网络的用例。

> **重要说明**：本记录**不宣称测试全绿**。这些失败未逐项判定是否由本次改动引入；其中相当一部分与本机 `.env` 配置、外部行情网络可达性相关。使用本仓库前，建议在自己的环境中重新跑一遍 `pytest`，并以 `scripts/check_config_drift.py` 与 `tests/test_config_schema_drift.py` 作为配置一致性的确定性检查。

其他已通过的验证：

- 配置拆分前后 `_FIELD_DEFINITIONS` / `build_schema_response()` 快照比对一致（见 §3.1）。
- `dsa_b4_compile.py` / `dsa_c5.py` 等对关键模块做 `py_compile` 语法校验。
- `dsa_b2_smoke.py`、`dsa_b2_health.py`、`dsa_b3_tls*.py` 等做 health 端点与 HTTPS 冒烟探测。

---

## 5. 未纳入发布的内容（清理口径）

| 排除项 | 原因 |
|---|---|
| `.env`、`.env.bak_*`（7 个）、`.env.lock` | 含真实凭据：`LLM_MINIMAX_API_KEY`、`TAVILY_API_KEYS`、`TUSHARE_TOKEN`、`TICKFLOW_API_KEY`、`TICKPLUS_API_KEY` 等；请从 `.env.example` 复制后自行填写 |
| `data/` | 含 `.admin_password_hash`、`.llm_usage_hmac_secret`、`.session_secret` 及 `stock_analysis.db`，均为运行时生成的密钥/数据 |
| `.venv/`（554 MB） | 虚拟环境 |
| `apps/dsa-web/node_modules/`（274 MB） | 前端依赖 |
| `logs/`、`reports/`、`*.log`、`*.out.log` | 运行日志与生成的分析报告 |
| `*.bak*`（56 个备份） | 优化前中间版本，仅作本机追溯 |
| `__pycache__/`、`*.pyc`、`.pytest_cache/` 等 | 缓存 |
| `static/`（51 个） | 前端构建产物，上游 `.gitignore` 已忽略，由 `npm run build` 生成 |

保留并发布：`.env.example`（优化后 66 KB，含补齐字段）、`requirements.lock`、`static/` 之外的全部源码与 `docs/` 文档素材。

---

## 6. 复现方式

**方式 A（推荐）**：直接使用本仓库，已含完整优化后源码与文档。按上游 `docs/DEPLOY.md` 配置 `.env`、安装依赖并构建前端即可。

**方式 B（从上游还原）**：

```bash
git clone https://github.com/ZhuLinsen/daily_stock_analysis.git
cd daily_stock_analysis
git apply --ignore-whitespace /path/to/patches/upstream-to-optimized.diff
```

再把本仓库中 13 个新增文件（见 §3，主要为 `src/core/config_schema/`、`data_provider/http_session.py`、`scripts/check_config_drift.py`、两个测试文件、`requirements.lock`）复制过去。

> 补丁描述的是**源码层面的优化改动**，不含本仓库的发布说明文件（`README.md` 顶部声明、`UPSTREAM.md`、`NOTICE`、`OPTIMIZATION.md`）与 `.gitignore` 追加规则；也不含被上游忽略的 `static/` 构建产物。生成时 CRLF 已统一为 LF，应用时建议使用 `--ignore-whitespace`。

---

## 7. 来源与许可

- 上游：<https://github.com/ZhuLinsen/daily_stock_analysis>，**MIT License**，Copyright (c) 2026 ZhuLinsen。原 `LICENSE`、`CITATION.cff`、`THIRD_PARTY_NOTICES.md` 均原文保留。
- 本次优化修改部分：Copyright (c) 2026 hn-hjp，同样以 **MIT** 许可发布。
- 第三方组件：AlphaSift（Apache-2.0）相关声明见 `THIRD_PARTY_NOTICES.md` 与 `src/services/screening/LICENSE`。
- 引用规范与可直接复制的署名文本见 `UPSTREAM.md`、`NOTICE`。

> 本仓库为个人二次开发版本，与上游作者无隶属或背书关系；仅供学习与技术交流，不构成投资建议。
