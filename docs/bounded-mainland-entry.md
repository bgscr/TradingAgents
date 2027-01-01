# 有界单股票入口

一次研究一只身份可核验的沪深股票。先区分入口，再判断是否具备运行条件。

| 入口 | 作用 |
| --- | --- |
| `start_tradingagents.ps1` 的默认菜单项 | 通用 CLI，默认使用 OpenAI。有界研究的预算和验收条件不适用于此入口。 |
| `start_tradingagents.ps1 -Full` | 受审安装上的普通 Full，按交易所日历和个股收盘证据选择最新合格交易日。 |
| `scripts/Start-MainlandAnalysis.ps1` 不加 `-Full` | 有界 Basic，支持菜单、向导或显式股票和截止日。 |
| `start_personal_research.ps1` | 独立的个人研究入口，有自己的预检、选项与报告目录。 |

**当前普通 Full、有界 Basic 和 Personal Full 的模型路径都要求 DeepSeek。** 仅使用 OpenAI 时，请停在离线核对阶段。通用 CLI 的结果不能用于 Full 验收。Personal 的 `-CheckOnly` 会检查凭据，范围与下列预检不同。

## 安装与离线预检

在 Windows 普通账户下，从受审安装的项目根目录使用 PowerShell 7。干净检出只提供源码。入口核验 `config/bounded_mainland_release.json` 绑定的安装根、项目文件、依赖和标准库字节，并要求使用本项目的 `.venv/Scripts/python.exe`。缺清单、路径不符或摘要变化时停止，按[安装与诊断说明](mainland-clean-start.md)复核。不要运行未激活的候选、复制其他机器的绑定或自行重算摘要放行。

下面两条命令可分别执行，均须保留 `-CheckOnly`。示例股票只用于说明输入格式。

```powershell
pwsh -NoProfile -File ./scripts/Start-MainlandAnalysis.ps1 -CheckOnly
pwsh -NoProfile -File ./start_tradingagents.ps1 -Full -Ticker 000001.SZ -CheckOnly
```

- Basic 检查源码、运行时绑定和已提供的参数，不进入向导，不验证身份或缓存，也不创建分析会话。
- 最新 Full 会启动本地选日子进程，检查证券身份、日历及个股收盘证据。`selection_verified` 只说明选日通过，`ready_for_live` 仍为 `null`。固定日期预检可另加 `-AnalysisDate YYYY-MM-DD`，检查相应的绑定与选日证据。
- 这两条预检命令都不读取项目凭据、不发起外部请求，不验证真实账户权限、网络、模型质量或最终报告。**不要通过移除 `-CheckOnly` 来排查失败。** 显式日期的 Full 在没有 `-Run` 时也可能进入收费确认流程。

有界 Basic 和普通最新 Full 的真实会话要求 `data/market_history/` 下已有 `market_history.sqlite3` 及配套的 `market_history.sqlite3.provider-requests.sqlite3`。文件存在检查不能证明库结构、归属或覆盖有效。缺失时应恢复同一项目经核验的配套存储，或另行安排受审初始化。不要创建空库、拼接旧记录或删除协调状态。真实会话可能写入共享缓存和协调库。遇到 `prior_dispatch_unreconciled` 时先核对未结清的调用，不要绕过拦截。

## 普通 Full 与日历诊断

显式调用根目录脚本时，普通 Full 要求 `-Full` 在选项首位，并指定 `-Ticker`。下面说明真实操作的边界，执行前须另有授权。

- 最新 Full 使用 `-Run` 和 `-UseProjectEnv`。`-Run` 本身就是启动确认，不再等待 Basic 的 `START`。不能同时传 `-CheckOnly` 或 `-AnalysisDate`。从无参数菜单选择 Full 并确认也会启动真实研究。
- 根目录脚本默认选择 `portfolio-research-v3`，要求受审激活策略和恰好 60 次的会话上限。`-ExpectedTradingDate YYYY-MM-DD` 只校验自动选日结果，不能改选历史日期。不匹配时在分析前停止，准备阶段可能已经使用额度。
- 先核验本地证据。按需可各尝试一次身份查询、近八个自然日的交易所日历查询和所选股票的日线查询。常规竞价日的日线补采最早在该日上海时间 16 时。选日后还可能单独请求一次五年日历，均计入同一预算。日历开市记录不能替代该股收盘证据。
- 在启用相应回看策略的普通 Full 中，个股资金流占比只用核验通过的缓存，缺失时留缺。融资余额可在本次预算内尝试一次查询。
- `-CalendarOnly` 也要求 `-Run` 和 `-UseProjectEnv`。由根目录脚本固定预算为 1，不传 `-SessionMaxCalls`。诊断至多尝试一次交易所日历请求，不分析证券、不调用模型、不生成正式研究报告。

## 有界 Basic

Basic 使用市场、情绪、新闻和基本面四名分析员，中文输出，研究和风险讨论各一轮。一次只建立一个新会话。核对屏幕显示的范围、费用和限制后，只有输入精确的 `START` 才确认启动。

- 不指定股票和日期时使用菜单。`-Guided` 需要交互终端，股票无默认值，默认截止日为上海时区的昨天，可能遇到休市或行情尚未发布。可输入 `/cancel` 取消。
- 显式选择须同时提供 `-Ticker` 和 `-AnalysisDate`。股票为六位数字加 `.SH`、`.SS` 或 `.SZ`，日期为不晚于上海当日的 `YYYY-MM-DD`。参数错误不会退回菜单。已核验的银行补充身份可用 `-BankSnapshot UUID:SHA256` 引用。向导需要更新身份时会另行要求 `UPDATE_BANK_IDENTITY:<代码>`，至多一次查询，计入本次额度。
- 默认以隐藏提示输入凭据。`-UseProjectEnv` 从项目根目录已有的 `.env` 读取 `TUSHARE_TOKEN` 和 `DEEPSEEK_API_KEY`。只接受不超过 64 KiB 的普通 UTF-8 文件，拒绝链接、缺键、重复目标键、空值和变量插值。不要把密钥写进命令、聊天、报告或版本库。手输模式只通过一次性匿名管道向财报准备进程传递 Tushare 凭据，独立复用进程不需要凭据。
- 只有显式指定股票和日期、使用 `-UseProjectEnv` 且不进入向导时，才可通过管道传入 `START`。管道中不要传凭据。非交互模式跳过报告另存和显示提示，输入结束、取消或断开连接都不授权重跑。

### 可选观察与缓存

以下四项可分别选择。表中的请求上限只针对该项，所有实际发送仍占用会话总额。事后补采不能证明资料在截止时已经可得。资金流和融资余额仅供辅助观察。

| 选项 | 范围和外部请求 |
| --- | --- |
| `-Moneyflow` | 至多一次 Tushare `moneyflow` POST。取截止日及此前 29 个自然日的 `net_mf_amount`，单位为人民币万元。只合计合格记录，不能推断持仓变化。 |
| `-MarginDate YYYY-MM-DD` | 单日融资余额 `rzye`，单位为人民币元。日期必须与本次已验证行情快照的交易日相同，否则不查询、不改期。至多一次 Tushare `margin_detail` POST。余额不表示净流量。 |
| `-PowerShellFundFlow` | 东方财富个股资金流占比。只读核验与本次证券、身份和截止日匹配的历史缓存，**零外部请求**。窗口为截止日及此前 7 个自然日，只用净占比和涨跌幅（%），排除金额和收盘价，不与 Tushare 净额相加。 |
| `-PowerShellNews` | 单页新闻，至多一次 GET，筛选截止日及此前 7 个自然日。向导固定选用此路径。需要 PowerShell 7.4 或更高的 7.x 版本，不重试、不重定向、不回退到浏览器或 Requests。 |

两个 PowerShell 选项均要求向导或显式股票和日期。新闻默认严格核验来源。`-NewsSourceIsolation` 可逐条排除缺少链接或来源不符的文章，敏感内容或全页校验失败仍拒绝整批。零条合格记录不能证明没有新闻，单页也无法证明历史覆盖完整。

选用融资余额或个股资金流占比时，程序先写 Basic 报告和 `basic-publication.json`，再处理符合条件的辅助观察。未形成有效决策时可跳过辅助观察。分别查看 `margin-balance.json` 和 `powershell-fundflow.json`。个股占比缺少合格缓存或摘要不符时标为不可用，不启动请求子进程，已发布的 Basic 结果保留。

`-ObservationCacheMode` 只约束融资余额、PowerShell 个股占比和 PowerShell 新闻，不控制 `-Moneyflow` 或财报。

- `retrospective` 为选用融资余额或个股占比时的默认回看策略。只读核验请求协调库中匹配的最新请求，要求单次成功、摘要和时间顺序有效，接收日期按上海时间须晚于截止日。命中保留原采集时间，不扣发送次数。旧占比记录缺少规范化摘要时，需用 `-FundflowObservationSha256` 提供独立核验的原回执 `normalized_sha256`。新闻不走这条跨会话复用路径。
- `disabled` 关闭这类历史复用。融资余额仍可能按条件请求，个股占比仍不联网。
- `as_known_on_date` 要求截止时可得的证据。当前三项回补来源在此模式下留缺，不补采。该选项不能把整个研究变成严格时点回测。

## 身份、日历与财报

代码后缀只说明输入格式。换股时重新核验权威身份、交易所、币种、上市区间、日历的自然日覆盖、行情缓存兼容性及会话预检。CURRENT 个人研究可在同一交易所内复用经核验的交易所日历。沪市 `tushare-sse-exchange-calendar-v2` 可供同所合格股票使用，旧版 `tushare-sse-current-calendar-v1` 仍限原证券。深市不能借用沪市日历，价格记录不能跨股复用。Basic 的日历准备至多请求一次沪市日历，深市须有可用的受信覆盖。缺少必要证据时停止，不推算交易日或补造价格。源码改变后需复核缓存兼容性，不得只替换清单中的哈希。

[财报准备](current-financial-statements.md)先按 86400 秒时效检查缓存。准备阶段最多发送三次财报请求，每个财报工作进程还受 180 秒上限约束。另一进程零网络复用，核对六项结果及原时间戳。`same_six_outcomes_and_timestamps` 允许包含已验证的缺口。通过后分析阶段仅读财报缓存。

只有策略允许的可选财报缺口可以降级。例如关键字段齐全、其余校验通过但核心字段覆盖低于 90% 时，可记为 `unavailable`，不生成财务事实。`passed_degraded` 表示准备通过且存在缺口。关键字段缺失、身份冲突或必需证据失败仍须停止。独立验收脚本默认严格，`--allow-optional-financial-gaps` 要求共享存储绑定。

Basic 的 `-SupplementalReportPeriod YYYY-MM-DD` 仅展示本次已核验的同股同报告期材料，不能绑定时在准备后停止，不另行获取或填补原缺项。[单份本地公告 PDF](local-company-announcement.md)只作报告附件，不上传模型，不增加新闻计数。

## 预算与结果核对

有界 Basic 和普通最新 Full 每次会话各限 1200 秒，监督进程在启动工作进程前开始计时。等待输入、准备和分析都占用时间，身份到期可能进一步缩短期限。Basic 的 `-SessionMaxCalls` 可设为 1 至 60，默认 60。财报准备前须留出三次额度，按实际消耗扣减。降低上限可能导致提前停止。

数据和模型调用合计计数，包括失败发送和格式修正。DeepSeek Flash / Pro 使用 `high`，单次输出上限 65536 个 token，SDK 重试为 0。入口提示中的模型重新生成次数不能作为重发依据，当前预算代码未放行该机制。不要在传输中断后自动补发。模型输入 token 数量和费用没有硬上限，失败请求也可能计费。

会话证据位于 `reports/bounded-runs/<会话ID>/`。按本次记录核对，缺少回执时保留未知状态。

1. 先看 `result.json` 的阶段、终态和停止原因。若有 `status_file`，按它定位 `run_status.json`，核对 `terminal_outcome_kind`、证据准入和 `reports_written`。完整报告以本次导出的 `report_exports/<导出ID>/complete_report.md` 为准。
2. 核对 `preparation-counts.json` 的准备消耗和分析余额。普通最新 Full 还要核对 `resolved-selection.json`、`physical-ledger/`、`physical-total.json` 和报告目录下的 `full-result.json`。不要把分析阶段计数当成全会话总数。
3. `completed` 只表示流程完成。`enhancement_incomplete` 时应分别核对 Basic 发布状态和各增强项。请区分研究与交易阶段的辅助建议和最终通过验证的决定。`not_configured` 表示能力未配置，`unsupported` 统计未获证据支持的主张，不衡量全文准确率。
4. 停止或超时时，按实际生成情况查看 `critical-stop.json`、`supervisor-result.json` 和[停止摘要](analysis-stop-summary.md)。先核对进程退出和会话状态，保留原始记录，不删除标记、不续跑旧图、不重置预算。新会话需要新的授权，也可能再次收费。
