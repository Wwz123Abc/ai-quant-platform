# 持仓账本

[AI量化交易分析平台](../README.md)的持仓账本模块，也可以单独部署使用。

一个可以自己部署的个人投资账本：把**美股、港股**记在一处，自动算持仓成本、盈亏、资产占比和收益走势。

- 支持多人注册使用，每个账号的记录互相隔离；也可以关闭注册，只给自己用。
- 数据只存在你自己的服务器上（一个 SQLite 文件），不经过任何第三方服务。
- 只用 Python 标准库，不用装任何依赖，一台最便宜的云服务器就够。
- 中文界面，绿涨红跌，手机和电脑都能用。盘中分时线以前一收盘价为界：线在它上面是绿色，下面是红色；收益走势曲线按每天相对前一天的走向分段着色：涨的一段绿色，跌的一段红色（2026-11-18 起）。

![首页：资产占比](docs/home.jpg)

![收益走势和持仓](docs/trend.jpg)

（截图里是 `demo.json` 里的示例数据。）

## 功能

- **今天：** 页面最上方一张卡片：今日盈亏，以及所有需要处理的事（漏记的拆股和合股、价格核对、超卖、系统状态、价格过期），点一下跳到对应位置；手机上次要的链接收进“更多”。
- **记一笔：** 股票买卖、拆股和合股、活期存款都在一个弹窗里录入；代码支持中文名、英文名搜索。
- **批量导入：** 上传券商 App 的成交截图，由 DeepSeek 或通义千问自动识别（需要开通，见下文），或者粘贴 Excel / CSV 表格，或者导入“账号”页导出的文件。识别结果先列成可修改的表格，标出可能重复的记录，确认后才保存。
- **持仓：** 移动平均成本、现价（可手动改）、当日涨跌、市值、浮动盈亏、总收益（浮动盈亏加已实现盈亏）；港股按港元记，汇总时折成美元。
- **拆股、合股：** 记生效日和比例（例如 1 拆 2、10 合 1），从那天起股数按比例调整、总成本不变，收益走势不会出现断崖。
- **漏记提示：** 点“刷新数据”时取持有美股的拆股、合股记录（新浪财经），和交易记录对照，列出可能漏记的拆合股；点“记一笔”会预填表单，核对后保存，也可以选“不用提示”。只是提示，不会自动记账。分红不记录，也不提示。
- **行情延迟测量**（2026-11-23）：`tools/latency_probe.py` 在美股开盘（北京时间 22:30 / 夏令时 21:30）由服务器 cron 自动运行约 6 分钟，对比腾讯、新浪、纳斯达克报价自带的时间和服务器时钟，结果写在服务器的 `data/latency/probe-日期.json`。只读行情，不碰账本数据；不随 `deploy.sh` 部署，手动放在 `/opt/stock-ledger/tools/`，cron 文件是 `/etc/cron.d/latency-probe`。
- **实时成交推送**（2026-11-23）：服务器可以接 Alpaca 的 IEX 实时行情（WebSocket，标准库自带实现，不加依赖）。在服务器上运行 `python3 app.py alpaca-key`（输入隐藏，会先向 Alpaca 验证密钥）后重启服务就生效；`alpaca-key off` 关闭。订阅你持有的美股（免费档上限 30 只），成交一出现就通过 `/api/events` 的 `quote` 事件推给打开着的页面，页面原地更新价格（服务器每 0.05 秒查一次新成交，页面马上重画、最多每 0.2 秒一次，按住按钮时暂缓；2026-11-25 前网页端因代码放错位置，推送其实没有生效）；每 10 秒存进账号的现价（页面按版本号只重读变过的那一侧：盘中只读自己的记录和现价，不反复下载收盘历史）；同一只股票哪个价格的成交时间新就用哪个（轮询价要比 Alpaca 成交新 3 秒以上才替换它，并同样立刻推给页面，所以 IEX 上很少成交的股票由轮询带着走；超过 20 秒的价格不算实时）。分时线末端跟着实时价格走，分钟数据盘中每 60 秒重新读一次（2026-11-26 起）。轮询（每 5 秒）盘中美股先问新浪（实测约比成交晚 4 秒，腾讯约 10 秒），新浪没答的再问腾讯，港股和收盘仍用腾讯。Alpaca 连接空闲时不再每分钟重连（2026-11-24 修：收到 pong 后的空闲被误当成读取超时）。只取常规交易时段、忽略碎股和盘前盘后成交。没有密钥时一切照旧。日志里每 5 分钟打印一次这段时间“成交到服务器的延迟”（量到数据到达时为止）、超过 2 秒的笔数，以及程序自身最长一次停顿，用来区分是行情源慢还是服务器慢。
- **盈利榜**（2026-11-20）：卖出赚钱的股票按已实现盈利从多到少排名，部分卖出和已清仓都在榜上；只读现有成交记录，不新增数据。
- **活期存款**（2026-11-11）：“活期存款”只记汇丰美元活期一个账户的美元余额，在表里直接改，计入现资产和资产占比（不计入盈亏），QuantLab 的规则也不读它。2026-11-20 起没有“出入金”：本金固定为 20,000 美元（`config.principal`），新转入的钱直接改这里的余额，已有的出入金记录已删除。人民币汇率（`config.cny`）在“刷新数据”时写入，取到之前按 6.8 折算并提示。
- **SGOV 按股票算**（2026-11-18 起）：SGOV 和别的股票一样，按现价算市值和涨跌，计入股票的只数和占比。**SGOV 的每月分红（利息）自动计入**：点“刷新数据”时从新浪财经的复权因子里取出分红（`app.py` 的 `us_dividends`），页面按你分红除息日持有的股数算金额，计入盈亏，在交易记录里标“自动”，不能编辑；你自己记过的分红不会重复算。只对 SGOV 自动计入（`index.html` 里的 `AUTO_INTEREST`），其他股票的分红不自动算。
- **持仓表里每只股票的“浮动盈亏”是相对剩余股数的平均成本；这只股票以前卖出赚的钱显示为“已实现”，收到的分红显示为“分红利息”**，三者加起来才是这只股票的总盈亏。
- **资产占比：** 环形图加明细，按总资产（股票含 SGOV）算；活期存款只用来核对账，不计入；明细里股票合成一行，每只股票的明细在“股票”持仓表里（2026-11-11 起不再有第二个“股票占比”圆盘，持仓表里新增“占股票 x%”）。
- **收益走势：** 每天的累计收益和收益率曲线，标出买卖点和拆合股、最高、最低、最大回撤；“收益构成”把累计收益分成股价涨跌和分红两部分，相加正好等于累计收益。
- **一年投资计划：** 从第一笔投资起算一年，显示进度、至今盈亏和资金加权收益率、年化收益率（满一年后固定为第一年的实际收益率）、日收益和日均收益，以及按月翻看的收益日历（每天一格，绿涨红跌）。
- **交易记录：** 按方向（买入、卖出、拆合股）、代码筛选，按月分组小计，点月份标题可折叠或展开（打开页面时只展开最近一个月）。
- **投资读书清单：** 12 本入门书，可以打勾记进度、写笔记。
- **刷新数据：** 点一下从腾讯财经、新浪财经取最新价格、收盘价和汇率。
- **系统状态（只有平台所有者能看）：** 首页底部显示本地备份、异地备份、恢复演练、行情接口和运行版本，超时或失败标 ⚠。行情接口每天 06:15 自检一次（也可以运行 `python3 app.py check-sources`）：主用和核对的接口必须正常，纳斯达克是备用，不通只做提示。部署、备份和恢复的做法见[运维手册](deploy/OPERATIONS.md)。
- **价格核对：** 每次刷新都用两个独立来源逐日核对美股最近 5 个交易日的收盘价：按腾讯、新浪、纳斯达克的顺序取前两个能用的，第一个用来记价，第二个用来核对；腾讯短暂取不到时先重试几次，还不行就用新浪记价、纳斯达克核对，照样完成核对。不一致、缺数据或数据过期时在持仓表下方列出；只有三个来源里只剩一个能用时才写明“没有完成核对”。
- **账号：** 用户名加密码注册登录；可以修改密码、导出全部记录、注销账号（同时删除全部记录）；注册页附隐私说明。

## 本机试用

需要 Python 3.10 或更新版本。

```bash
git clone https://github.com/Wwz123Abc/ai-quant-platform.git
cd ai-quant-platform/ledger
python3 app.py serve
```

用浏览器打开 http://localhost:5090 ，点“注册”建一个账号，进去后点“刷新数据”取行情。

想看示例数据：注册后另开一个终端运行 `python3 app.py import 你的用户名 demo.json`，再刷新页面。

> Windows 上如果报 `ZoneInfoNotFoundError`，先运行 `pip install tzdata`。

## 部署到服务器（Ubuntu + nginx）

登录需要 **HTTPS**（登录凭证只在 HTTPS 下保存），所以需要一个域名。下面的命令都在服务器上执行。

```bash
# 0. 装好 git、nginx 和 certbot（Ubuntu 自带 Python 3）
sudo apt update && sudo apt install -y git nginx certbot python3-certbot-nginx

# 1. 建一个专用用户，把代码放到 /opt/ai-quant-platform，账本目录链接成 /opt/stock-ledger
sudo useradd --system --home /opt/stock-ledger --shell /usr/sbin/nologin stockledger
sudo git clone https://github.com/Wwz123Abc/ai-quant-platform.git /opt/ai-quant-platform
sudo ln -s /opt/ai-quant-platform/ledger /opt/stock-ledger
sudo mkdir -p /opt/stock-ledger/data
sudo chown -R stockledger:stockledger /opt/stock-ledger/data

# 2. 开机自启的后台服务
sudo cp /opt/stock-ledger/deploy/stock-ledger.service /etc/systemd/system/
sudo systemctl daemon-reload
sudo systemctl enable --now stock-ledger

# 3. nginx 反向代理（先把 deploy/nginx.conf 里的 ledger.example.com 改成你的域名）
sudo cp /opt/stock-ledger/deploy/nginx.conf /etc/nginx/sites-available/stock-ledger
sudo ln -s /etc/nginx/sites-available/stock-ledger /etc/nginx/sites-enabled/
sudo nginx -t && sudo systemctl reload nginx

# 4. 免费 HTTPS 证书
sudo certbot --nginx -d 你的域名

# 5. 每天凌晨自动备份数据库（保留最近 30 份）
sudo cp /opt/stock-ledger/deploy/stock-ledger.cron /etc/cron.d/stock-ledger

# 6. 用浏览器打开 https://你的域名 ，注册你的账号
# 7. 只给自己用的话，注册完就关闭注册
sudo -u stockledger python3 /opt/stock-ledger/app.py registration off
```

**注意：** 在服务器上运行 `app.py` 的命令（导入、备份、重置密码等）时，要用 `sudo -u stockledger python3 app.py ...`，不要直接用 root 运行。否则新建的文件属于 root，后台服务没有权限读写。

在中国内地的服务器上用域名对外提供网站，需要先完成 ICP 备案。开放注册给别人用，意味着你在替他们保管财务记录，要对数据安全负责（《个人信息保护法》）；`static/privacy.html` 是一份隐私说明模板，请按你的实际情况修改，并补上你的联系方式。

### 开通截图识别（可选）

截图识别可以用 **DeepSeek**（`deepseek-flash` 模型）或**阿里云百炼**的通义千问（`qwen-vl-max`），都是按量付费，每张截图一般几分钱。

1. 在 DeepSeek 开放平台或阿里云百炼控制台创建一个 API Key（以 `sk-` 开头）。
2. 在服务器上运行 `sudo -u stockledger python3 /opt/stock-ledger/app.py vision-key`，粘贴 Key（只粘贴一次）。命令会自动判断是哪一家的 Key，并先确认 Key 有效再保存。不用重启。

每个账号每天最多识别 20 张，全站每天最多 300 张，识别失败的不计数，可以在 `app.py` 开头修改。截图会发送给所选的识别服务，隐私说明里已经写明。没有开通时，导入窗口里的截图识别按钮不可用，粘贴表格和导入文件照常可用。

### Docker（实验性）

```bash
docker compose up -d --build
docker compose exec ledger python app.py users
```

服务只监听本机的 5090 端口，前面同样需要 nginx 或 Caddy 提供 HTTPS。数据保存在名为 `ledger-data` 的 Docker 卷里。在中国内地，从 Docker Hub 拉取镜像可能很慢或失败，需要配置镜像加速。

## 日常维护

| 要做的事 | 命令（服务器上加 `sudo -u stockledger`） |
| --- | --- |
| 查看所有账号 | `python3 app.py users` |
| 有人忘记密码 | `python3 app.py reset-password 用户名`，把打印出的重置码（24 小时有效）告诉对方；对方在登录页点“忘记密码？”，输入用户名、重置码和新密码 |
| 删除账号 | `python3 app.py delete-user 用户名`（账号和全部记录一起删除） |
| 开通截图识别 | `python3 app.py vision-key`，按提示粘贴 DeepSeek 或阿里云百炼的 API Key（输入时不显示，只粘贴一次）；`vision-key off` 关闭 |
| 开放或关闭注册 | `python3 app.py registration on` 或 `off` |
| 手动备份 | `python3 app.py backup`（存到 `data/backups/`） |
| 命令行取行情 | `python3 app.py refresh 用户名` |
| 导入数据 | `python3 app.py import 用户名 文件.json`，格式见 `demo.json`，和“账号”页导出的文件相同 |
| 更新到新版本 | `cd /opt/ai-quant-platform && sudo git pull && sudo systemctl restart stock-ledger` |
| 指定持仓分析的使用者 | `python3 app.py platform-owner 用户名`（只有这个账号能打开 `/lab/`）；`platform-owner off` 关闭 |
| 把只读密钥写给程序 | `python3 app.py read-key 用户名 文件`：新建该账号的只读密钥，直接写进文件的 `LEDGER_TOKEN=` 一行，不显示；旧密钥失效 |

全部数据就是 `data/ledger.db` 这一个文件，换服务器时把它复制过去就行。

**从单人版升级：** 旧版本只有一个密码、没有用户名。升级后第一次启动会自动把原来的全部记录移到账号 `admin` 下，用 `admin` 和原来的密码登录。

## 数据来源和免责声明

- **行情来源：** 股价和日 K 线来自腾讯财经，汇率、金价、拆股记录和核对用的日 K 线来自新浪财经（纳斯达克备用），用的是它们网页上公开的接口。
  - 这些接口不是正式授权的数据服务，随时可能变化或失效，也可能有几分钟延迟；
  - 请只用于个人记账，并遵守数据提供方的使用条款。
- **隐私：** 点“刷新数据”时，服务器会把这个账号持有的股票代码发给上面两个网站查询价格。除此之外，记录不会离开你的服务器。行情、K 线、金价是所有账号共用的，但每个账号只能读到自己交易过的股票的数据，看不出别人持有什么。
- **记账规则：** 移动平均成本、卖出结转、拆合股的处理（也能处理分红记录，但页面上不再录入分红）都写在 [static/calc.js](static/calc.js)，首页使用，测试见 [tests/calc.test.mjs](tests/calc.test.mjs)。只读密钥接口只给出买入和卖出，拆股前的记录已按比例折算，方便只认识买卖的程序直接使用。
- **不是投资建议：** 成本和收益都是按公式估算的，实际数字以券商或银行的单据为准。本项目不提供任何投资建议。

## 技术说明

- `app.py`：
  - 后端只有这一个文件：Python 标准库的 HTTP 服务器加 SQLite；
  - 负责账号（PBKDF2 密码哈希、HttpOnly Cookie、错误 5 次锁定 15 分钟、同一 IP 每小时最多注册 3 个）和数据的增删改查（`/api/c/<集合>`、`/api/d/<集合>/<id>`）；
  - 也负责取行情（`/api/refresh`，每个账号 30 秒内只能刷新一次）、批量导入（`/api/import`）和截图识别（`/api/recognize`）。
  - 每个账号最多 5000 条记录，全站最多 2000 个账号，可以在 `app.py` 开头修改。
- `static/`：前端页面，纯 HTML、CSS 和 JavaScript，不需要构建。
  - `index.html` 是账本首页；
  - `reading.html` 是读书清单；
  - `login.html` 是登录和注册页，`account.html` 是账号页，`privacy.html` 是隐私说明。
- 数据按“集合”分开保存，每条记录是一个 JSON 文档：
  - 每个账号自己的：交易 `trades`、活期存款 `cash`（`balances` 里按币种记余额；旧的单币种记录 `currency`/`amount` 也能读）、设置和现价 `config`、读书进度 `reading`（旧的学习计划进度 `plan` 已不再使用，数据保留）；
  - 所有账号共用、只能由服务器写入的：收盘价 `history`、K 线 `candles`、金价和汇率 `watch`。

欢迎提 Issue 和 Pull Request。

## 许可

[MIT](LICENSE)。
