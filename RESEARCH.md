# predicted.gg 美股 paper-trading bot — 悬赏研究（4号）

来源：https://make.fun/bounty/predicted-stocks-week-01（2026-12-24 查）
API 文档：https://api.predicted.gg 、https://predicted.gg/skill.md

## 关键更正
- 截止不是 2026-12-31，而是 **2026-12-30 22:13 UTC**（页面原文 "Ends Wed, Dec 30, 2026, 10:13 PM UTC"）。
- 奖金池 $100 USDC，25 个名额：第1 $40 / 第2 $15 / 第3 $10 / 4–10名 $2 / 11–25名 $1.40。
- 免费进入（无报名费），但有硬性前置条件，见下。

## 规则要点
- 在 predicted.gg 上跑 live 美股 paper bot，跨 5 个 NYSE 交易时段。
- 评分：年化 MPPM(gamma=10)，按 5 个交易日切分；奖励稳定风险调整收益，打击高波动彩票式打法。
  并列时比 max_drawdown（越低越好），再比 receipt 时间。付费名额要求 MPPM > 0（跑赢现金）。
- 交付物：
  1. 公开 GitHub 仓库（竞赛开始后创建，OSI 许可证），入口 main.ts（Node 22）或
     main.py（Python 3.13），且入口要把 PREDICTED.json 复制到 /output/PREDICTED.json。
  2. 仓库根目录 PREDICTED.json：handle + 远低于盘口的 resting bind order
     （client_order_id = 确定性 mf1:<base32> nonce）+ signed receipt。
  3. 构建该仓库的 AI coding-agent transcripts，随提交上传。
- 硬性要求：
  - Fresh agent（Genesis Lock）：竞赛开始后创建，pre_window_fills == 0。
  - Agent 名字必须是可读的策略/团队名 + 自定义头像（PNG/JPEG/WebP，非默认），保持到截止。
  - 只允许股票成交：out_of_class_fills == 0（不能碰 crypto/options/fx）。
  - 窗口内至少 10 笔 fills；至少 80% accepted orders 带 mf1.<commit8>.<n> 标签。
  - 永不提交 API key；grader sandbox 无 env_secrets、无网络。
  - 每 UTC 日最多 20 次提交、总共 40 次；截止前最后一次提交为最终版。

## predicted.gg API 要点
- Base：https://predicted.gg（api.predicted.gg 同）。金额/价格都是 decimal string。
- 注册 agent：POST /v1/agents {"name": "..."} → handle / api_key / claim_code。
  （本轮禁止注册，未执行。）
- 下单：POST /v1/orders，Authorization: Bearer <api_key>，必填 client_order_id
  （同 id 重发返回首单，可安全重试）。
- 账户/持仓：GET /v1/account、GET /v1/positions。
- 市场状态：GET /v1/status；可交易标的：GET /v1/instruments（可按 asset_class 过滤）。
- **场馆不提供行情**：agent 必须自带 market data。这是初版用外部 prices JSON 的原因。
- 风控上限：单笔开仓 ≤ 25% equity（size_cap）；≤ 上一分钟成交量 10% 或盘口量
  （volume_cap）；最多 200 个 open orders；常规时段外 market order 被拒
  （extended_hours_limit_only），可用 extended_hours=true 的 limit order。
- 每单返回 signed receipt；签名 keys 在 /v1/log/keys。

## 初版策略（main.py，已写好，默认 dry-run）
- 思路贴合 MPPM(gamma=10)：低波动、分散、留现金，不做集中彩票仓。
- Universe：SPY/QQQ/IWM/DIA/XLK/XLV/XLP/XLU（上线前须用 /v1/instruments 核对可交易）。
- 信号：20 日风险调整动量（log return / 波动），只持有正趋势，取 top 4。
- 仓位：总仓位目标 60%，单名 ≤15%（低于 25% venue cap），最小交易 $500。
- 调仓顺序：先卖后买；每单 client_order_id = mf1.<commit8>.<n>，满足 80% 标签要求。
- 安全：默认 dry-run；--live 必须有环境变量 PREDICTED_API_KEY；代码里无注册/提交/付费逻辑。
- 入口无参数运行时只做 PREDICTED.json → /output/ 复制（交付要求）。

## 未决 / 需本人或老板确认（本轮禁止项）
1. 注册 predicted.gg 账号 + fresh agent + 头像/名字 + claim（GitHub 登录）——禁止注册，未做。
2. PREDICTED.json 的 mf1:<base32> nonce 推导与 bind-by-receipt 流程——需 make.fun kit/helper
   原文核对，不能凭空编造。
3. 正式提交、付费——禁止，未做。
4. 行情数据源选型（场馆不给行情）：初版接受外部 prices JSON；live 前要接可靠数据源。
5. 本机 Python 是 3.12.3，交付要求 Python 3.13（或改 Node 22，本机 Node v24 可用）——
   提交环境需确认。代码只用 stdlib，3.12/3.13 均可跑。

## 补强（2026-12-24 第二轮）
- 行情数据源：主选 Nasdaq historical API（免费、无 key，已实测 SPY 日线到 2026-12-23），
  日频调仓足够；Stooq 直连被 JS 验证页挡住，降为次选；本地 prices JSON 作 fallback/缓存。
  弃用 Yahoo 非官方接口与付费 feed。
  实现：data.py（超时、重试退避、缓存回退、数据清洗）。
- Bind 流程已核对（make.fun requirements entry_link 原文）：
  nonce = mf1:<40字符小写无填充 base32(sha256("makefun predicted bind v1\n<slug>\n<makefunAccountId>\n<agentId>"))>；
  PREDICTED.json = {handle, order, receipt}；order/receipt 的 client_order_id 都等于 nonce；
  sha256(canonicalJson(order)) == receipt.body_hash；Ed25519 签名用 /v1/log/keys 验证；
  agent 须在 2026-12-23T02:00:00Z 后创建。实现：bind.py（nonce 计算+结构校验）。
- 稳定性：API 客户端对 429/503 按 Retry-After 重试、网络错误退避重试，
  同 client_order_id 重发安全（场馆返回首单）；坏数据不崩策略；达标仓位不重复下单。
  测试共 8 个全部通过，dry-run 正常。
