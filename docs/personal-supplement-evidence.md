# Personal Full 补充证据

Personal Full 默认在完整报告里单列一项已审核的本地媒体参考。另有默认关闭的事后附录，须在核心报告发布和用量结算后才可附加。两条路径均保留 Tushare 主数据、原新闻索引、规则评级和数据验收。需求见 [RFC #16](https://github.com/bgscr/TradingAgents/issues/16) 和 [实施跟踪 #21](https://github.com/bgscr/TradingAgents/issues/21)。

## 完整报告中的独立媒体参考

首期只处理 `600895.SH` 发行人新闻缺少正文时的一篇证券之星盘中触及涨停报道。Personal Full 从本机独立审核目录读取，研究图不接收材料。正式决策和独立研究综合结束后，应用在 `complete_report.md` 中以“独立媒体参考（MyAgentSearch）”展示固定短句、事件分钟和原文链接，并将完整报告纳入导出摘要。保留原有新闻缺口。读者可对照原文，多 Agent 推理没有使用这条材料。

`-SkipAnalysisEvidence` 关闭此读取。`-SkipNews`、Basic 和 CheckOnly 均不读取。此功能与 `-SupplementEvidence`、`-ReplayArchivalMedia` 相互独立。没有额外模型或数据调用，不启动 MyAgentSearch，不访问网站，不把研究上下文发给搜索服务。

v1 本地交换相对于 `reports/personal/`，按以下顺序交接两个文件。

1. 在 `.myagentsearch/captures/<sha256>.json` 放置捕获包。文件名是完整文件字节的 SHA-256。顶层只含 `contract="personal-analysis-news-capture.v1"`、`reader_revision="222239c22e964170abc2f68e9db75a7416a329f4"`、`ticker`、`session` 和 `articles`。这是 TradingAgents 的本地交换格式。单篇文章使用本文末尾的媒体字段。取得时间 `acquired` 必须是带明确偏移的实际时刻，正文短句及其 UTF-8 SHA-256 只在本机复核。
2. 审核者独立核对原文、来源、证券、显示时间、时区和取得记录，确认这些公开事实可供报告引用后，在 `.myagentsearch-reviews/<ticker>/<session>/news.json` 发布选择记录。它仅含 `contract="personal-analysis-news-review.v1"`、`ticker`（规范代码）、`session`（交易日）、`reviewed_at`（实际审核完成时刻，须含偏移）和 `packet_sha256`。捕获方只写收件目录；审核目录应由审核者控制。摘要绑定文件字节，真实性及时点仍依赖可信采集和独立审核。

事件与报道必须发生在所选交易日。发布、取得、审核依次发生，审核最晚为该日上海时间 15:00，同时不得晚于运行时钟。事后消息、只有取得日期的记录、重复或多篇记录均不展示。链接使用 `MAS-<正文短句摘要>` 供人核对。任何材料都不进入工具选择、结构化提交、修复提示、分析员消息、证据目录或决策审计。模型即使搭配合法工具引文，也可能转述错误，因此不能靠过滤某个引用前缀保证隔离。

本地只读任务与研究并行。读取时限为 0.5 秒，受原会话截止约束。发布时只使用已经按时完成的结果，不等待磁盘，不补写已发布报告。正常发布路径的 `analysis_evidence.status` 记录 `ready`、`missing`、`disabled`、`timeout` 等状态。`ready` 只说明审核材料可用。报告写成后才记录 `news/supplement` 的 `reviewed_fact_rendered`。图执行中止或研究综合因预算停止后走恢复发布时跳过展示。

### 封存后的合成研究对照

[scripts/personal_media_analysis.py](../scripts/personal_media_analysis.py) 提供仅限断网实验的 `analyze_synthetic`。正常 Personal Full、PowerShell 和生产者都不调用它。本阶段唯一分析角色是本地确定性模型替身。它只对照 Tushare 同日交易状态与一条已审核的盘中报道，提出一个待核问题。它无法证明触板、收盘封板或正式评级正确，也不推断收益和覆盖改善。正式模型依然看不到补证。

1. [配对用例](../tests/test_personal_media_analysis.py) 在 Python Full 入口读取时留存同一份 v2 审核记录及捕获包字节。报告发布、用量结算且入口返回后，测试负责人以 `FrozenFull` 绑定这两份字节、本次运行 ID、交易日、最终回执、导出清单、完整报告和决策审计。交接时固定 `fingerprint()`，分析时单独传入该摘要。不重读审核目录。摘要只检查交接后是否发生替换，无法证明采集真实性或审核权限。既有磁盘回执未保存当时的审核记录摘要，不可从旧报告和事后目录拼出可信交接。
2. 复用 `core_binding`、严格的审计快照模型及原有审核校验。仅接受本次已展示的 `600895.SH` 证券之星报道，保守限定事件分钟为上海时间 09:30–11:30 或 13:00–15:00。保留出版时间和时区、实际取得与审核时刻、原文链接以及正文、响应、捕获包与审核记录各自的摘要。拒绝错股、错日、迟到、未审核、v1、公告和历史回放材料。交易状态必须来自同股、同日 Tushare v2 快照。日线观察与取得时间按收盘后口径核验，要求收盘 ≤ 观察（如有）≤ 取得 ≤ 审计创建 ≤ 当前时刻。无评级运行保留原终态。
3. 调用者省略 `SyntheticBudget` 时关闭。显式传入有限的会话单调钟和墙钟截止值后，每个预算对象最多准入一次本地推理，推理失败也占用该次。额外本地上限一秒。仅在有界步骤之间检查时限和取消，不能中断阻塞调用。新的 Python 上下文只接收审核事件和交易状态的有限字段、引用、交接摘要与固定任务。没有工具、消息历史、记忆、任意模型回调或传输。此处的上下文隔离不提供操作系统沙箱。
4. 替身按交易状态选择关系和待核问题，程序按审计的状态来源独立核对。只允许精确的请求摘要、双引用和枚举选择。结构错误、引用调换、错误关系、评级、自由文本和工具请求一律拒绝，不修复或重试。返回值仅驻留内存，不改报告、回执、审计、覆盖、评级、记忆或主预算。详见 [ADR 0015](adr/0015-render-decision-reports-from-the-validated-contract.md) 和 [ADR 0023](adr/0023-block-decisions-for-current-mainland-suspensions.md)。

| 审计记录 | 可表达的对照 | 允许追问 |
|---|---|---|
| 当日有交易 | 与报道相容，触板尚待核实 | 该分钟逐笔成交或收盘价与适用涨停价的差异 |
| 同日停牌且无交易决定 | 与报道冲突 | 停牌范围是否覆盖报道时点 |
| 交易状态未知 | 无法判断 | 当日交易状态能否核实 |

复验使用下文的合成环境、双仓固定源码及外部父子进程断网。在已有测试命令中加入 `tests/test_personal_media_analysis.py`。无生产者环境时配对用例跳过，消费者夹具仍可运行。停牌及状态未知仅有角色边界用例。

### 正常入口自动提供研究参考的前提

- 生产者须在 Full 之外通过独立批准的发现和传输交付可复核的原始响应、实际取得回执及独立审核记录。核验目录权限隔离与标的覆盖。无合格材料就保留缺口，不补造、不回填，不用公告或搜索摘要替换 Tushare。
- 下一阶段由入口负责人在读取当时固定审核选择，正式发布和结算成功后交给独立工作进程。沿用已有关闭选项。无材料、禁用、时间不足、无独立额度或缺少权限时自动跳过。该设计不要求用户填写新字段。
- 真实模型仍须另行授权并通过传输与入口守卫验证。另设持久化的一次性预算，按运行绑定，计算输入、输出和费用上限。每次物理请求发送前入账，超时、取消、交付未知均不重试。外部监督器须能终止工作进程。不能动用主预算、提高上限或续期。真实模型只选择闭集字段，摘要由可信适配器绑定。
- 验证 Windows PowerShell、跨进程取消、重复启动、时钟和审核文件替换，再考虑自动展示带双向引用、明确标识的独立说明。只允许追加独立产物，任何失败均保持正式导出和退出码。扩大来源或讨论正式决策影响须另审来源契约、策略规则和对照证据。

### Reader 候选与独立审核的 v2 交换

v2 延用同一固定收件目录和审核目录。MyAgentSearch 的 `agent_reach.media_capture.export_news` 使用 WebChannel 的请求构造器，通过调用方注入的传输接收原始 Reader 响应。当前只有断网传输经过验收。导出器在读完时读取时钟，将单篇候选独占写为 `.myagentsearch/captures/<sha256>.json`。包使用 `personal-analysis-news-capture.v2`，其中 `reader_revision` 与 `exporter_sha256` 分别绑定 Reader 模块和导出模块的 LF 规范化源码 SHA-256，`reader_response_sha256` 绑定未改写的完整响应字节。页面正文中的出版者与显示时间作为待核线索。Reader 标头的时间不能代替原文出版时间。

审核者使用独立取得的原文和实际采集回执。审核记录 `personal-analysis-news-review.v2` 保留 v1 的证券、会话、审核完成时间和候选摘要，并增加闭合对象 `checked`。原文提供 `publisher`、`url`、`ticker`、`kind`、`published_local`、`publication_zone` 和 `body_sha256`（与候选同一原始短句的 UTF-8 摘要）。采集回执提供 `acquired_at`（保留含偏移的实际读完时刻）和 `reader_response_sha256`。审核者核实当时确有这份响应、确有该原文及其时间依据，并授权报告引用后，才从审核者控制的目录发布记录。部署时应在操作系统层禁止采集者写入审核目录；本地合同校验不设置账户权限。消费端要求两个 v2 版本相配，逐项比对；来源不同、同股换文或时点冲突都无法放行。直接从候选复制字段不构成独立审核。v1 保持原验收口径。

要在无需填写新选项的情况下默认取数，仍需在 Full 进程之外部署获准的限额传输和发现入口，保留可信的原始响应与实际采集回执，隔离采集与审核账户权限，并让独立审核者在收盘前核对来源和发布记录。当前代码只消费按时存在的审核材料。历史回放包不能生成先前时点的审核记录。

双仓断网用例在 Windows 运行，使用下文的合成夹具环境和短名测试临时目录。给测试进程设置 `MYAGENTSEARCH_OFFLINE_CHECKOUT` 为[生产者合并版本](https://github.com/bgscr/MyAgentSearch/commit/acf36ec4ecf0b7bb916838312e5ef800f282f9f1)的源码目录，`MYAGENTSEARCH_OFFLINE_PYTHON` 为其已有解释器；使用 TradingAgents 测试环境运行 `python -B -m pytest -q -p no:cacheprovider --basetemp $testTemp tests/test_personal_media_pair.py tests/test_personal_reviewed_report.py`。这些变量仅用于测试。

## 事后附录的使用

给原有的 `start_personal_research.ps1 -Ticker 600895.SH -Run` 增加 `-SupplementEvidence` 即可选择附录。原命令仍是普通 Full，可能使用付费账户。验证本功能请使用下方的离线测试。Basic、CheckOnly、SkipNews、主门禁失败，以及缺少最终回执的运行都不进入补证。PreparedData 仅接受显式的补证回放。

当前 MyAgentSearch 固定版本为 `bd64360044bdbca6f2a16c2aa30c71ba810a7ef4`。该版 MCP 暴露 `get_status`，没有生成 A 股公告候选文件的命令。TradingAgents 实现了只读文件接口，可以消费单独交付的候选清单。仓库没有安装或启动 MyAgentSearch，也没有启用在线搜索。生产者的安装、真实候选命中率及线上导出仍待上游验证。[固定版本的 MCP 实现](https://github.com/bgscr/MyAgentSearch/blob/bd64360044bdbca6f2a16c2aa30c71ba810a7ef4/agent_reach/integrations/mcp_server.py)

### 候选文件和独立审核的原文

下列路径均相对于本地 `reports/personal/`。材料只保存在本机。文件交换的两个输入由不同角色提供。

1. 候选发现器仅交付 `.myagentsearch/<证券>/<会话>/candidates.json`。目录使用 `600895.SH` 格式。v1 内容示例如下。起止时刻必须与所选会话精确匹配。候选编号只用于查表，不作为路径、网址或命令使用。

   ```json
   {"contract":"myagentsearch-candidates.v1","revision":"bd64360044bdbca6f2a16c2aa30c71ba810a7ef4","ticker":"600895.SH","session":"2026-11-27","start":"2026-11-20T00:00:00+08:00","cutoff":"2026-11-27T15:00:00+08:00","candidates":["doc-1"]}
   ```

2. 审核者独立核对原始发布链、正文版本和观察记录，按 UTF-8 JSON 字节计算 SHA-256，交付 `.supplement-originals/<SHA256>.json`。在同一条命令传 `-SupplementOriginalsSha256 <SHA256>`。包的字段为 `contract`（`personal-reviewed-originals.v1`）、`ticker`、`session` 和按候选编号索引的 `originals`。不要从候选文件取得这个审核摘要。没有对应审核记录的候选不进入正文。
3. 每条原文记录包括 `ticker`、`kind`（`announcement` 或 `article_body`）、`publisher`、`document_id`、`url`、`published_at`、`available_at`、`retrieved_at`、`body`、`body_sha256` 和可空的 `comparison`。三个时间分别是该版本发布时间、可得时间和实际观察时间，均须包含秒和明确时区。三者须按顺序位于选定会话前七天零点至收盘 15:00 的闭区间。缺精确时间、事后才观察到的版本均被排除。正文必须有与当前标的一致的“证券代码”或“股票代码”标识。正文 SHA-256 针对原样 UTF-8 正文，核验后最多展示 240 字摘录。完整离线样本由 Windows 测试中的 `original()` 生成。
4. 发布主体是审核者认定的原作者。发行人使用 `issuer:600895.SH` 格式，交易所自身的文件使用 `sse` 或 `szse`。转载保留原发布主体和原始文档 ID。链接仅限对应交易所的 `www.sse.com.cn/disclosure/`、`www.szse.cn/disclosure/` 或披露平台 `static.cninfo.com.cn/finalpage/` 下的普通文件路径。接收端不访问链接，也不接受跳转、查询参数、端口、用户信息或任意主机。
5. 相同原发布者与文档 ID、相同正文哈希或相同 URL 会合并，包括通过第三份材料关联起来的转载。跨组且原发布者独立的材料才可记为独立一致。首版可机械对比的口径是同一证券、会话和已审核事件的会议日期。传 `{"event":"agm-2026","metric":"meeting_date","value":"2026-12-07"}` 时正文须有与事件年份、日期对应的唯一“2026年年度股东大会会议日期：2026-12-07”表述。其他正文可使用 `null`。相反的日期在附录中并列保留来源和摘要。同一发布链的分歧也保留并标明其独立性。

审核包的外部摘要固定了所选字节。来源和历史观察时间依赖审核者的独立原始记录，不能凭散列或搜索摘要产生。候选版本字段用于选择适配协议，不是软件签名。用于合成回放时，把候选与已审核记录放在同一份 `myagentsearch-replay.v1` 包中，用 `-SupplementReplaySha256 <SHA256>` 选择 `.supplement-replay/<SHA256>.json`，回执注明 `reviewed_replay`。线上文件交换模式为 `candidate_file`。

## 交付与预算

正常发布会在原运行目录写入 `appendices/supplement-evidence-v1/appendix.txt` 和 `evidence.json`。最终回执只增加 `supplement_evidence`，包含状态、两个相对路径与 JSON 摘要。JSON 的 `files` 同时绑定可读附录的精确字节。JSON 记录 Personal run、图 run、原核心报告字节、导出清单和决策审计的摘要。相同输入重复发布复用已有附录，冲突的重放不能覆盖已有文件。

每次至多读取一份 8 KiB 候选文件和一份 256 KiB 审核包，最多 12 条候选；回放只读取一份 256 KiB 包。两种模式的网络请求上限均为零，不读取 Cookie，不向子进程传递凭据。总尝试额度已满、剩余时间不足、权限失败、断连、超时、包无法核验分别降级；核心报告和原退出码继续可用。补证设置 4 秒的本地工作时限，服从更早的 Full 截止点并在 Full 总截止前预留 1 秒；在补证时限内另为发布保留 1 秒。如果进入附录时总时限已不足，标准输出返回超时，磁盘保留已完成的核心回执。时间检查在有界操作之间进行，PowerShell 的原总时限仍然生效。

## 本地双仓公告导出实验（v2）

本地 MyAgentSearch 分支 `feat/tradingagents-announcement-export` 提供 `agent-reach announcement-export`。本次配对的生产者提交是 `222239c22e964170abc2f68e9db75a7416a329f4`。消费者单独固定了已审查适配模块的 LF 归一化 SHA-256。单凭文件中的版本字段或摘要不能鉴别程序身份；下方联测先核对两个工作树干净且 HEAD 与指定提交相符。v1 继续使用自己的固定版本。v2 需要显式选择，常规 Full 和远端 v1 分支都不依赖这个本地提交。

生产者目前只实现上交所公告目录的**合成传输边界**。没有注册线上接口。每次调用分配一个新的尝试 ID，成功时先写定位文件，接着原子发布本次终态；空成功、超时、没有适配器、额度用尽和无效响应可以区分。定位文件列出目录行中的标的、原始发布者、公告 ID、版本、原始 URL 和精确发布时间，通过摘要关联本次源响应。读取者只接受本次标准输出中返回的 `<attempt>.<sha256>` 票据；生产者退出码 2 表示没有可交接的新票据。具体命令和预算见生产者分支的 `docs/announcement-export.md`。

在原入口同时传 `-SupplementEvidence -SupplementTicket <票据> -SupplementOriginalsSha256 <独立审核包摘要>`。v2 审核包使用 `personal-reviewed-originals.v2`，除 v1 的标的、会话和原文映射外还必须有本次 `attempt`。每条原文要有独立核实的 `version`。双方基于协议标签、证券、原作者、官方文档 ID、官方版本和原始 URL 重算同一个候选 ID；两份公告互换会被排除。消费者还检查目录和审核记录的发布时间，并沿用 v1 正文、可得时间、观察时间和转载核验。一次尝试只能绑定一个 Full run；失败保留其原因和摘要，不转用旧票据或 v1 清单。所有 v2 附录注明断网实验。附录用 `selected_attempt` 和 `selected_result_sha256` 保留调用者选择的票据；定位文件损坏等已知问题另有固定原因码。POSIX 在占用票据后同步占用文件的目录和父目录。Windows 已验证进程间的独占创建和重读，突然断电后的持久性尚未实测。

以下命令只执行双仓断网联测。先进入交付的 TradingAgents 功能 worktree，把 `$expectedConsumer` 设为交付回执中的完整消费者提交号。

```powershell
$env:MYAGENTSEARCH_OFFLINE_CHECKOUT = 'C:\prj\worktrees\MyAgentSearch-announcement-export'
$env:MYAGENTSEARCH_OFFLINE_PYTHON = 'C:\prj\MyAgentSearch\.venv\Scripts\python.exe'
$env:TRADINGAGENTS_OFFLINE_COMMIT = $expectedConsumer
$env:PYTEST_DISABLE_PLUGIN_AUTOLOAD = '1'
$env:PYTHONDONTWRITEBYTECODE = '1'
$env:PYTHON_DOTENV_DISABLED = '1'
$env:TUSHARE_TOKEN = 'synthetic-example'
$env:DEEPSEEK_API_KEY = 'synthetic-example'
$t = Join-Path $env:USERPROFILE ('.ta' + [Guid]::NewGuid().ToString('N').Substring(0,8))
if (Test-Path -LiteralPath $t) { throw 'Expected a new test directory' }
& 'C:\prj\TradingAgents\.venv\Scripts\python.exe' -B -m pytest -q -p no:cacheprovider --basetemp $t tests/test_announcement_pair.py
```

正式启用前仍须获得官方目录接口资料与访问授权、可执行的物理请求总预算与硬超时，以及真实公告版本、原件与三类时间的独立留存记录。目录候选、合成数据、事后抓取时间均不能补出历史可得证据。

## 在 Windows 离线复跑

在功能 worktree 的 PowerShell 7 中，使用已安装项目依赖的 Python。以下测试只产生新的临时合成工作目录。PowerShell 入口测试使用临时虚拟环境中的测试传输，替换金融与模型远程调用并拦截网络。

```powershell
$python = 'C:\prj\TradingAgents\.venv\Scripts\python.exe'
$env:PYTHON_DOTENV_DISABLED = '1'
$env:PYTHONDONTWRITEBYTECODE = '1'
$env:PYTEST_DISABLE_PLUGIN_AUTOLOAD = '1'
$env:TUSHARE_TOKEN = 'synthetic-example'
$env:DEEPSEEK_API_KEY = 'synthetic-example'
# 为旧式 Win32 路径上限留出空间。每次使用全新、私有的 pytest 临时目录。
$testTemp = Join-Path $env:USERPROFILE ('.ta' + [Guid]::NewGuid().ToString('N').Substring(0, 8))
if (Test-Path -LiteralPath $testTemp) { throw 'Expected a new test directory' }
& $python -B -m pytest -q -p no:cacheprovider --basetemp $testTemp tests/test_personal_supplement_cli.py tests/test_personal_candidate_exchange.py tests/test_personal_appendix_pilot.py
```

### 本机验证结果

2026-11-29 在 DESKTOP-IC6D8A3 使用 PowerShell 7.6.9 和 Python 3.14.10。上面的三个测试文件在最终源码上分两组运行，合计 **44 passed**。

| 范围 | 结果 | 实际检查 |
| --- | --- | --- |
| `test_personal_supplement_cli.py` | 1 passed，154.24 秒 | 原版 PowerShell 与 Python 入口。CheckOnly、默认关闭、候选文件正例、回放错标的与超窗、转载合并、独立来源冲突、发现超时、SkipNews 和 Basic。逐次核对补证前后的核心文件摘要、评级、全部原回执字段及退出码。 |
| `test_personal_candidate_exchange.py` 和 `test_personal_appendix_pilot.py` | 43 passed，27.10 秒 | 独立审核摘要、拒绝原因、预算和时间边界、原文与可读附录摘要、发布中断恢复和既有合成合同。 |

本机未开启 Win32 长路径。长临时路径曾在核心决策审计创建 268 字符临时文件时失败；Windows 系统临时目录也无法通过 ReportStore 的原生目录句柄检查。以上结果使用新建的短名用户私有测试目录，沿用原来的路径和权限检查。改动涉及的 Python 文件均通过 Ruff；全库 Ruff 在其他文件报告 570 项。没有运行付费 Full、在线搜索或全库 pytest。


## 已封存 Full 的独立媒体回放

先完成 Personal Full，再由审核者在本机准备材料，独立核对发布方、原文定位、证券、来源显示的发布时间与时区依据、实际取得时间和正文短句。审核包文件放在当前项目的 `reports/personal/.media-replay/<sha256>.json`。调用者通过独立渠道确认该文件的 SHA-256（精确文件字节），摘要本身不能证明发布者签名。沿用同一入口：

```powershell
.\start_personal_research.ps1 -Ticker 600895.SH -ReplayArchivalMedia -MediaRunId $runId -MediaPacketSha256 $reviewedSha256
```

此模式只读取指定的已完成 Personal Full 和本地审核包，独立于 `-Run`、`-CheckOnly` 和公告参数。退出码 0 表示已写入新的 `appendices/archival-media-v1/evidence.json`；2 表示选择、核验或写入失败。路径相对于所选 Personal 运行目录。重复发布、已存在的目标和跨运行复用均拒绝。核心报告、评级、原回执及覆盖计数保持原值。

`personal-reviewed-media.v1` 是封闭 JSON 对象，字段为 `contract`、`run_id`（Personal 运行 ID）、`report_sha256`（核心报告字节）、`audit_sha256`（审计内的规范摘要）、`ticker`（600895.SH）、`session`（交易日）及 `articles`（恰好一篇）。审核者从同一盘中事件的快讯中选一篇代表报道，再固定审核包摘要。空包或多篇均整包拒绝，即使发布或触及时刻不同。所选记录须具备：

| 字段 | 约束 |
|---|---|
| `publisher`、`ticker`、`kind` | 固定为 `stockstar`、`600895.SH`、`limit_up_touch`。 |
| `url` | `https://stock.stockstar.com/RB<交易日八位数字><八位数字>.shtml`，仅作原文定位，无请求或跳转。 |
| `published_local`、`publication_zone` | 来源显示的本地时间精确到秒，格式为 `YYYY-MM-DD HH:MM:SS`；独立核实的时区须显式填写 `Asia/Shanghai`。事件和发布均须在所选交易日，事件不晚于发布，发布不晚于 15:00。 |
| `acquired` | 仅含 `precision` 和 `value`。精确时刻用 `instant` 和带偏移的 ISO 时间；只知日期用 `date` 和 `YYYY-MM-DD`。仅接受已发生且可证实晚于截点的获取；日期级获取须晚于会话日期，且不得晚于上海当前民用日期。输出保留 `precision: date` 与原日期，另用 `acquisition_date_comparison_zone` 标明校验使用的日历；不据此补写获取时刻或来源时区。 |
| `body`、`body_sha256` | 审核的单句事件正文与其 UTF-8 摘要。标题、推荐、其他证券及额外文字均拒绝。输出只含结构化事件分钟、来源定位、时间和摘要。 |

附录类型为 `archival-media-appendix.v1`。一份有效审核包只产生一篇结构化媒体记录。回溯材料不作为截点当时已取得的证据。可运行 `python -m unittest tests.test_personal_media_replay` 在 Windows 上用合成包验证。

### 两只股票的断网验收

600895.SH 的盘中媒体规则用于完整报告的独立参考段落。600919.SH 的公告用例通过同一 PowerShell Full 入口显式选择 `-SupplementEvidence -SupplementTicket … -SupplementOriginalsSha256 …`，使用既有 v2 合成目录和独立审核包。附录在报告封存后发布。文本分别列出目录候选数和经正文、URL 或发布主体及文档 ID 去重的原文组数，并显示代表原文的版本及取得时间。有候选而无相应审核原文时，逐条记录 `reviewed_original_missing`。空目录与目录超时有独立的终态。上述数量只描述本次断网材料的可用性，正式覆盖和评级由 Full 原流程计算。

运行两股断网用例需 Windows 和现有的两个开发环境。银行公告配对用例要求生产者工作树干净且 HEAD 精确为 [2f92a4246a4ac44cc09602765650bada41989996](https://github.com/bgscr/MyAgentSearch/commit/2f92a4246a4ac44cc09602765650bada41989996)，公告模块的协议指纹仍按原合同校验；不得用 #9 合并提交替代该固定提交。通用 v2 公告配对和媒体配对分别沿用上文各自的生产者版本要求。未设置生产者目录的跨仓用例属于跳过，不算验收通过。设置上文的 `MYAGENTSEARCH_OFFLINE_CHECKOUT` 和 `MYAGENTSEARCH_OFFLINE_PYTHON`，选择短名、空的合成临时目录，以现有 TradingAgents 测试解释器运行：

```powershell
python -B -m pytest -q -p no:cacheprovider --basetemp $testTemp tests/test_personal_bank_announcement_pair.py tests/test_personal_preanalysis.py
```

上线前仍需以实际发行人原件验证目录字段、文档版本、发布时点及其精度，独立取得原文并留存实际可得和取得时间。当前公告票据只接受断网模式，审核包也不含可供分析前选择的审核完成时间。
