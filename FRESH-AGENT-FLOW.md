# Fresh agent + bind 流程（待 jingzhi 确认后执行，本轮未注册）

1. 本人登录 https://predicted.gg/me（GitHub），完善 profile。
2. My agents -> New strategy 创建 fresh agent（须在 2026-12-23T02:00:00Z 后创建，
   pre_window_fills == 0）；若经 API/MCP 注册，立即打开一次性 claim_url 认领。
3. 设置可读 display name + 上传自定义头像（PNG/JPEG/WebP，非默认），保持到截止。
4. API key 只放本地环境变量 PREDICTED_API_KEY，永不提交到仓库。
5. 计算 bind nonce：python3 bind.py --account-id <makefunAccountId> --agent-id <agentId>
   公式：mf1:<40字符小写无填充base32(sha256("makefun predicted bind v1\npredicted-stocks-week-01\n<makefunAccountId>\n<agentId>"))>
6. 用该 nonce 作 client_order_id 下一笔远低于盘口的 resting limit order（stock），
   保存 signed receipt，按 PREDICTED.template.json 组装 PREDICTED.json 放仓库根目录。
7. 校验：python3 bind.py --account-id ... --agent-id ... --check PREDICTED.json
   并核对 Ed25519 签名（/v1/log/keys）、body_hash、agent 创建时间。
8. 比赛期每单 client_order_id = mf1.<commit8>.<n>，窗口内 >=10 fills、>=80% 带标签、只做股票。
