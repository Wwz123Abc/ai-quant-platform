# AI量化交易分析平台

一个人用的美股投资平台：记账、分析、按规则管理持仓，三件事放在同一个网站、同一个登录下。目标和取舍见[目标说明](docs/goals.md)。

线上地址：https://wwz.hk.cn （首页是持仓账本，持仓分析在 `/lab/`，只有指定的一个账号能进）

| 模块 | 做什么 | 技术 |
| --- | --- | --- |
| [持仓账本](ledger/) | 记录美股、港股，自动算成本、盈亏、资产占比、收益走势和一年投资计划 | Python 标准库 + SQLite，零依赖 |
| [持仓分析](quantlab/) | 个股分析、持仓规则（按规则给出建议订单）、均线回测和参数扫描、模拟盘、AI 研报、机器学习选股、自动交易（模拟券商） | FastAPI + React/TypeScript，LightGBM，TradingAgents |

## 分析端和执行端

- **分析端**：想买一只股票时，`个股分析` 给出趋势和风险、时点基本面、AI 评级、和现有持仓的相关性，以及按你的规则能不能买、最多买多少。
- **执行端**：`持仓规则` 页每周从账本同步真实持仓，按你设定的规则（目标仓位、单只上限、SGOV 储备）给出建议订单；你逐条确认后自己去券商下单，成交后在账本记一笔。趋势、基本面和 AI 评级只作为提醒，不会生成订单。

系统不会替你下单；实盘交易需要券商连接器，并且要先满 8 周模拟盘。

## 架构

```
浏览器 ──HTTPS──> nginx（wwz.hk.cn）
                    ├─ /        ──> 持仓账本  127.0.0.1:5090   SQLite：账号、交易、活期
                    └─ /lab/    ──> 先问账本 GET /api/sso：是平台所有者吗？
                                    是 ──> 持仓分析 127.0.0.1:8010   SQLite：行情缓存、模拟盘、AI 台账、交易账户
                                    否 ──> 跳回账本登录

持仓分析 ──只读密钥──> 账本 GET /api/holdings（只能读交易和活期）
持仓分析 ──> 腾讯/新浪行情、SEC 财报、DeepSeek（AI 研报，每月预算上限）
```

两个模块各自独立运行、独立部署：账本可以单独给别人用；持仓分析在本地电脑上也能单独运行（用访问令牌登录）。

## 目录

```
ledger/      持仓账本：app.py（服务器和命令行）、static/（页面）、tests/（端到端测试）、deploy/
quantlab/    持仓分析：src/quantlab/（Python 包）、web/（React 工作台）、tests/、docs/、deploy/
docs/        平台文档：目标说明、路线图、市场调研
```

## 本机试用

```bash
cd ledger && python3 app.py serve
```

```bash
cd quantlab && pip install -e ".[ml]" && python -m quantlab serve
```

**怎么用：[使用手册](docs/用户手册.md)**

各模块的完整说明：[持仓账本](ledger/README.md) · [持仓分析](quantlab/README.md) · [部署到服务器](quantlab/docs/deploy.md) · [目标说明](docs/goals.md) · [路线图](docs/roadmap.md) · [市场调研](docs/research/2026-10-market-research.md)

## 测试

CI 在每次提交时运行：账本的两组端到端测试（只读密钥、平台登录检查），持仓分析的单元和接口测试（Python 3.11 和 3.13）、前端类型检查、lint 和测试，以及两个 Docker 镜像的构建。

> 仅用于学习和研究，不构成投资建议。回测和模拟结果不代表未来表现。

## 历史

这个仓库由 `stock-ledger` 和 `quant-lab` 两个仓库合并而来（2026-10），两边的提交历史都保留在 `ledger/` 和 `quantlab/` 目录下。
