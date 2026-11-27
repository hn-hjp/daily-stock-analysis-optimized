# 上游项目与来源声明

## 1. 项目来源

| 项 | 值 |
|---|---|
| 上游项目 | Daily Stock Analysis（DSA）/ 股票智能分析系统 |
| 上游仓库 | <https://github.com/ZhuLinsen/daily_stock_analysis> |
| 上游作者 | ZhuLinsen |
| 上游许可证 | **MIT License**，Copyright (c) 2026 ZhuLinsen |
| 上游许可证文件 | `LICENSE`（本仓库原文保留，未修改） |
| 本仓库 | <https://github.com/hn-hjp/daily-stock-analysis-optimized> |
| 本仓库性质 | **个人二次开发版本（unofficial derivative）**，与上游作者无隶属、合作或背书关系 |
| 本仓库修改部分 | Copyright (c) 2026 hn-hjp，同样以 MIT 许可发布 |

本仓库**不是**上游的官方分支、镜像或续作；它是从上游 main 分支快照出发、在本地部署并做代码优化提升后的独立发布。

## 2. 引用时必须注明的来源

依据 MIT 许可证「须在所有副本或实质部分中包含版权声明与许可文本」的要求，**任何引用、转载、分发或基于本仓库的二次开发，都应保留并注明上游来源**。可直接复制以下署名文本：

> 本项目基于 [ZhuLinsen/daily_stock_analysis](https://github.com/ZhuLinsen/daily_stock_analysis)
> （Daily Stock Analysis，MIT License，Copyright (c) 2026 ZhuLinsen）进行二次开发。
> 优化与修改部分 Copyright (c) 2026 hn-hjp，同样以 MIT 许可发布。
> 本仓库地址：https://github.com/hn-hjp/daily-stock-analysis-optimized

英文版本：

> This project is an unofficial derivative of
> [ZhuLinsen/daily_stock_analysis](https://github.com/ZhuLinsen/daily_stock_analysis)
> (MIT License, Copyright (c) 2026 ZhuLinsen).
> Modifications Copyright (c) 2026 hn-hjp, also licensed under MIT.
> See https://github.com/hn-hjp/daily-stock-analysis-optimized

配套文件：

- `LICENSE` —— 上游 MIT 许可原文（必须随副本保留）。
- `NOTICE` —— 本仓库版权归属汇总。
- `CITATION.cff` —— 上游学术引用元数据（原文保留）。
- `THIRD_PARTY_NOTICES.md` —— 第三方组件声明（原文保留）。

## 3. 上游快照信息

| 项 | 值 |
|---|---|
| 快照载体 | `repo.zip`，顶层目录 `daily_stock_analysis-main/` |
| 分支 | `main` |
| 获取日期 | 2026-11-25 |
| 条目数 | 1498（其中 1339 个文件） |
| 基线校验 | zip 内 `LICENSE` 与本地 `LICENSE` 字节完全一致 |
| commit hash | **未提供**：zip 快照不含 `.git`，无法定位精确提交；实际版本以上游仓库为准 |

本仓库不含上游 git 历史。需要历史、issue、PR 或最新版本，请访问上游仓库。

## 4. 学术引用

上游 `CITATION.cff` 要求研究用途引用论文，原文保留于本仓库根目录：

> Zhu, L., Shi, Y. (2026). *DSA: Evidence-Aware LLM-Agent Orchestration for Multi-Market Stock Research*. arXiv:2608.26990. <https://arxiv.org/abs/2608.26990>

## 5. 第三方组件

上游 `THIRD_PARTY_NOTICES.md` 声明：

- **AlphaSift** —— <https://github.com/ZhuLinsen/alphasift>，**Apache License 2.0**，引用修订 `9f522747caafd3c0b1ddb7e14d5cf44c8580b6cf`；涉及 `src/services/screening/**/*.py` 与 `strategies/*.yaml`，许可副本见 `src/services/screening/LICENSE`。

该声明与相关许可文件在本仓库中原文保留，未作改动。

## 6. 关系边界

- 本仓库的优化改动与验证记录见 `OPTIMIZATION.md`；相对上游的完整差异见 `patches/upstream-to-optimized.diff`。
- 本仓库问题请在本仓库提 issue；上游缺陷与新版本请到上游仓库，勿交叉提交。
- 本仓库未发布任何密钥、运行时数据或构建产物；清理口径见 `OPTIMIZATION.md` §5。
- 上游 README 原文保留在本仓库 `README.md` 中（仅在文件顶部追加了二次开发声明区块）。

## 7. 免责声明

本仓库为学习与技术交流用途的个人二次开发版本，仅供研究参考，不构成投资建议。软件按 MIT 许可证「按原样」提供，不含任何明示或默示担保。
