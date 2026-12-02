# WhatsApp Chiller Plant Agent

The configured WhatsApp group can review Hotel ICON operating recommendations, check plant observations, record operator feedback, and approve proposals. The offline demo uses four simulated chillers. Group mode uses read-only plant data. Set DEEPSEEK_API_KEY in the local .env to enable the optional natural-language classifier.

## Hotel ICON 接入

本机已导入 2026-12-01 交接快照。策略引擎和适配代码在仓库内，模型、点表和运行记录保存在 Git 忽略的 `data/`。在新机器上，先用 Node.js 24+ 安装 npm 依赖，再执行：

```sh
npm run hotel:import -- /path/to/hotel_icon_handoff_20261201
python3 -m venv .venv
.venv/bin/python -m pip install -r scripts/hotel-icon/requirements.txt
npm run hotel -- replay 历史策略 2026-11-07 11:02
```

计算引擎需要 Python 3.10+。macOS 的 XGBoost 需要 OpenMP 动态库。本机已在项目虚拟环境中配置。回放仅依赖 Node 和历史记录。再次导入只补齐缺失文件。每个群启动后会索引新记录，首次索引不会向群里补发旧建议。

| 群内提及助手或引用它发出的策略 | 可查内容 |
| --- | --- |
| `有無需要加機？`、`最新策略` | 香港采样时间、当前与建议组合、增减容量、负荷和水温 |
| `历史策略 2026-11-07 11:02` | 该香港时间分钟内最后一条记录 |
| 引用策略回复 `批准`、`拒绝` | 新鲜且仍为最新的 Hotel ICON 整组策略可由审批员登记决定 |
| 引用策略回复 `已启动 WCC1`、`已停 WCC4` 、`已改到 7.5 度` 或 `WCC1 已改到 7.5 度` | 保存该策略对应步骤、报称值、发言人和时间 |
| 引用策略发仪表照片 | macOS Apple Vision 本机识别带标签的供水设定值。不确定时请现场改用文字 |
| 引用策略回复 `换好了吗？` | 分列审批、逐项现场报告、两小时内下一条组合和设定记录 |
| `现场点位`、`查 WCC4` | 从 InfluxDB 读取运行反馈；全表含总回水和分组供水点，显示时间、缺测或过期 |
| `泵轮换`、`回路水温`、`冷却塔状态`、`告警` | 设备建议、分区供回水温和带时间的运行快照 |
| `策略依据`、`负荷预测`、`舒适度`、`预测误差` | 规则依据、1 小时序列和 24 小时峰值、两区室温、到期预测与实测误差 |
| `节能日报 2026-11-07` | 对应日期已通过完整性与自检审核的报告 |

`H…` 标识一条不可变的 Hotel ICON 推荐。超过一小时、或有更新策略后，旧建议仅供回放。群成员可分别记录设备反馈和审批结果。审批不向现场设备发令。旧版 `S…` 申请仍可按原编号处理。

### 多账号群的申请与投票

已配置群的成员默认都有审批权限。登录 Bot 的账号也可以从手机发送指令、引用申请修改机号、参与投票，和其他成员使用相同的权限规则。在手机上可以直接输入 `@bot 开启二号机`。机器人按消息 ID 跳过自己自动发出的回复。

| 群成员发的消息 | 机器人回复 |
| --- | --- |
| 单独发送 `@bot`、原生提及机器人或发送 `发起申请` | 给发起人一张五分钟有效的选择票。选择启停后生成审批票 |
| `@bot 加开一号机`、`麻煩加開 WCC4`、`申请开启二号机`、`停止三号机` | 立即回复带编号的申请和「确认操作／取消操作」投票，十分钟有效 |
| `wcc2转wcc1`、`@bot CH2轉CH1`、`二号机转一号机` | 一张「切换机组 WCC2 → WCC1」审批票。引用回复 `改成 WCC3` 修改转入机组 |
| `@bot ct1转ct2`、`CT1 切換到 CT2` | 发一张「切换冷却塔 CT1 → CT2」审批票。引用回复 `改成 CT3` 可修改转入塔。支持 CT1–CT4 |
| `CWP1转CWP2`、`PCHWP1转2`、`SCHWP6转5` | 冷却水泵、一次冷冻水泵、二次冷冻水泵均支持 1–6 号。每次切换生成一张票。引用旧票回复 `改成 CWP3` 或 `CWP1转CWP3` 即可替换 |
| 引用申请或投票回复 `改成三号机` | 旧申请失效，发出新申请和新投票。修改人可以自己确认 |
| `检查一号机`、`檢查四號機` | 查 1–4 号机的反馈、功率、模式和告警；WCC4 双路功率须同时间才合计 |
| `开3号`、`2号转1号`、`开个大机` | 发起人先选设备，再发审批票 |
| `查CT1`、`开CT2`、`已开CT1` | 分别查风机和阀门反馈、发单塔审批票、记录现场报称 |
| `先开CH2，确认运行后再停CH4` | 生成一张 `WCC-SEQ` 票。引用它报告各步骤，再问 `进度` |
| `WCC1+WCC4转WCC1+WCC2，并改水温为7.5度` | 记录原组合、目标组合、变化机组及各台供水设定 |
| `WCC2设到7.5度` | 发 `WCC-SET` 票。引用回复 `改成8度` 修改目标，`已改7.5度` 记录实值 |
| `@bot 查 #CHILLER-20261118-0002` | 用旧编号中的香港日期和分钟查历史推荐 |
| `@bot 查询 2 号机` 或 `@bot 报告` | 直接返回查询结果 |

群聊申请采用香港时间，编号格式为 `设备-动作-YYMMDD-HHmm`。例如：

```text
[编号] CT-SW-261202-1249
[申请] 切换冷却塔 CT1 → CT2
[依据] 工程师申请切换冷却塔
[时效] 10min · 12:59:17 截止
```

`WCC-ON`、`WCC-OFF` 分别表示冷机启动和停止，`WCC-SW`、`CT-SW`、`CWP-SW`、`PCHWP-SW`、`SCHWP-SW` 表示对应设备切换。设备序号和切换方向见申请行。编号在群内唯一，同一分钟同类事件第二笔起加 `-02`、`-03`。修改在原申请编号后加 `-R2`、`-R3`，例如第二笔申请的第二版是 `CT-SW-261202-1249-02-R2`。只有最新版有效，截止时间不变。启动改成停止等动作变化会换用对应事件编号，后台关联原申请。后台按秒保存每版的创建时间、到期时间和上一版编号。原有日期在前的编号和 `S…` 编号继续有效。投票和文字回复共用申请编号。

换泵支持简繁中文名称和大小写缩写。跨组申请会标记「跨组」。CWP 和 PCHWP 按 1–4、5–6 分组，SCHWP 按 1–3、4–6 分组。该标记只区分设备分组。

检查点位与审批分开。读数缺失或有分歧时，群聊仍能登记审批结果。设备连接只读。审批票每张只处理一次。

### 粤语、英语与策略解释

`今天为啥不加开小机`、`今日點解冇加開細機` 和 `Why didn't we start the small chiller today?` 都能直接在群里问。可指定香港日期和时间，例如 `2026-12-02 15:52 點解唔開細機？`。助手查询截至该分钟的推荐、现场组合与分档原因，缺测或冲突会标注。控制记录无法证明设备操作的实际原因。

`停低CH1先，等佢停定先至開CH4`、`Stop CH1, wait until it stops, then start CH4` 会生成同一类顺序申请。引用回复 `Change to CH3` 可改单机或换机目标，`等陣先` 或 `hold` 暂缓，`confirm` 和 `cancel` 可作出决定。操作申请和审批选项沿用中文。

设备别名、编号范围、大小机及泵分组见 `kb/equipment.json`，模型术语和提示词见 `kb/language.json`。模型用于补充语言理解。目标设备、操作权限、待确认状态和有效期由程序校验。每个群的 SQLite 保存申请、版本、审批事件、待发回执与现场反馈。英语、粤语和混合用语的端到端例句见 `test/cantonese.test.js`。

### 历史对话回放

`node eval/replay-chat.mjs "/path/to/_chat.txt"` 会在内存中回放 WhatsApp 导出，统计各类回复，并将带编号的历史策略和本地推荐记录的原组合、目标组合逐项核对。这个检查关闭在线模型与设备访问。缺失的引用和投票上下文由独立测试用例模拟。

现场报称、指令下发和设备反馈分开记录。无机号的调温反馈只能关联单一调温目标。设定值解析使用交接程序的 4–15°C 读数范围；设备允许设定的温度应以现场配置为准。

### 更新分析数据

在本地 `.influx.env` 配置只读连接及 `INFLUX_MEASUREMENT`。以下命令分别计算策略与预测、运行告警检查、检查冷却塔，并把结果写到项目的私有目录。

```sh
npm run hotel -- recommend
npm run hotel -- warnings
npm run hotel -- towers
npm run hotel -- replay 最新策略
```

已导入点表并配置 Python 和 InfluxDB 时，连接群后会自动刷新分析数据。可在 `.env` 用 `HOTEL_ICON_ANALYTICS=0` 关闭或用 `1` 显式开启。推荐按小时计算，告警和冷却塔按十分钟窗口检查。窗口内成功的调度任务会去重。`HOTEL_ICON_NOTIFY=1` 可设置新群默认开启提醒。群内保存的开关优先。未开启时仍可主动查询和回复。也可以让 `HOTEL_ICON_RUNTIME` 指向已有后端的运行目录，从那里读取新记录；已有计算进程时保持本项目的调度关闭。

要接入已有节能日报，运行 `npm run hotel -- savings --date YYYY-MM-DD --report-dir /path/to/day-output`。接受师姐产出的汇总 CSV、自检表、两张报告图和同日工作簿。缺少完整报告时群助手会显示待复核。交接包没有生成原始节能核算表所需的完整计算程序。

### 编号解释与主动提醒

冷量对比用 `WCC-CAP`，策略解释用 `WCC-WHY`。正文为 `[编号] [结论] [依据] [来源]`。编号显示香港回复时间，来源行显示数据时间。引用回复「预测哪里来的」会从群数据库恢复当时的证据和预测时段。解释编号不接受操作审批。

在已配置的群里发 `查看提醒`。审批员可发 `开启全部提醒`、`关闭转机提醒` 或 `开启水温提醒` 等。用 `转机建议`、`水温建议` 可按需查询。服务只主动通知新增且有效的小时建议。首批历史数据静默导入。

| 消息 | 群内反馈 |
| --- | --- |
| `WCC-ADV` | 提示当前组合、目标组合、待开和待停机组。回复 `已开WCC4`、`转机完成` 或引用询问 `进度` |
| `CHW-ADV` | 提示当前记录、建议值和适用机组。回复 `WCC2 已改 7.5`、`全部已改7.5` 或引用建议发仪表照片 |

同一小时同目标去重。仍待反馈时，下一个有效小时提醒。目标已达到、建议被拒绝或转机期间暂缓调温时，相应提醒停止。收到、批准、报称完成和点位吻合分开记录。群内确认不向现场发令。

### 独立后台工具

运行 `npm run hotel -- tools list` 列出入口，`npm run hotel -- tools 名称 --help` 查看参数。工具使用私有工作目录 `data/hotel-tools/`。文件参数建议使用绝对路径。候选模型、报表、日志与群助手的在线资料分开保存。

| 用途 | 工具 |
| --- | --- |
| 小时建议、24 小时预测和节能日报邮件 | `recommendation-mail`、`forecast-mail`、`savings-mail` |
| 设备故障、告警规则和冷却塔 | `alarms`、`alarm-runner`、`tower-monitor`、`legacy-alarms`、`legacy-alarm-runner` |
| 运维 | `hourly`、`periodic`、`zones`、`return-temperature`、`simulate-preview` |
| 训练、持续学习和回测 | `train`、`load-history`、`acl`、`acl-online`、`acl-hybrid`、`acl-history`、`acl-update`、`benchmark`、`acl-scheduler` |
| 只读容量分析和时段记录 | `capacity`、`capacity-report`、`water-log` |
| macOS 任务预览 | `acl-agent`、`capacity-agent`、`savings-agent` |

```sh
npm run hotel -- tools recommendation-mail
npm run hotel -- tools forecast-mail
npm run hotel -- tools savings-mail --date 2026-12-01 --result-dir /path/to/audited-day
npm run hotel -- tools alarms
npm run hotel -- tools acl-scheduler --once
npm run hotel -- tools capacity --dry-run
npm run hotel -- tools train --local-csv /path/to/load.csv --skip-influx
```

邮件默认生成预览，正文带编号，图表和附件保存在 `data/hotel-tools/previews/*.eml`。需要发送时，配置本机的 `HOTELICON_SMTP_HOST`、`HOTELICON_SMTP_PORT`、`HOTELICON_SMTP_USER`、`HOTELICON_SMTP_PASSWORD`、`HOTELICON_EMAIL_FROM` 和对应收件人，再使用 `--send`。建议、预测、冷却塔分别用 `HOTELICON_EMAIL_TO`、`HOTELICON_24H_EMAIL_TO`、`HOTELICON_CT_EMAIL_TO`。节能日报支持个人与普通收件人分组。独立调度器使用自己的环境配置。日报任务用 `HOTELICON_SAVINGS_SEND=1` 开启邮件发送。

新版告警采用现场 CE 规则，持续同一故障最多邮件通知三次。小时策略的主动提醒按群配置。各后台任务默认独立运行，不会自动安装系统服务。

本机分析调度启用时，明确报出且已覆盖当前全部运行机组的一致水温可同步至该群私有时段工作簿及配置副本。也可运行 `npm run hotel -- tools water-log`。同步依赖交接脚本和 `@oai/artifact-tool`，可通过 `HOTELICON_ARTIFACT_TOOL_MODULE_PATH` 指定模块目录。容量分析优先读取同步后的副本；机组切换中和无明确设定值的反馈仅保留在群数据库。

交接包缺少 `run_daily_audited_savings.py` 和 `influx_point_map.csv`。已有日报可直接审核；外部核算程序通过 `HOTELICON_DAILY_SAVINGS_CALCULATION_COMMAND` 接入。无点表时只生成逻辑指令预览。训练使用 Date、Time 及冷负荷列，可用 `--local-load-col` 指定列名。

## Run the local demo

Install Node.js 24 or later, then run the following commands from the repository root:

```sh
npm ci
npm test
npm run demo
```

The replay uses an in-memory SQLite database. It walks through a recommendation, a request for its rationale, a change of target, operator confirmation, and a status report. It runs offline after dependency installation.

## Connect a WhatsApp test group

1. Run `npm start`. In WhatsApp on the test account, open **Linked devices** and scan the terminal QR code. The terminal lists the groups visible to that account. Copy the ID of the intended test group.
2. Stop the process, then run `TEST_GROUP_ID='YOUR_GROUP_ID@g.us' npm start` with the actual group ID. The identified members of this group can now submit and approve proposals.

## Group roles and single-person confirmation

Identified members of the configured group have **approval permission by default**. For explicit exceptions, set VIEWER_IDS for read-only members and OPERATOR_IDS for members who may submit requests but cannot approve another member’s request. APPROVER_IDS continues to work for explicitly designated approvers. Without a sender identity the account has viewer access.

Configure exceptions and the independent-approval rule in the local .env file:

```dotenv
VIEWER_IDS=
OPERATOR_IDS=
APPROVER_IDS=
SECOND_APPROVAL_ACTIONS=
```

By default, one member can request, revise and confirm a manual start or stop.
Confirmation is a separate text reply or poll vote. This also applies to
unexpired requests that were waiting for a second person before restart.

Separate account IDs with commas. To re-enable independent approval, set
`SECOND_APPROVAL_ACTIONS` to `start`, `stop` or `start,stop`. While enabled,
protected requests require an approver who neither submitted nor edited them.

## Other group interactions

An unaddressed, indirect request can trigger a five-minute “需要助手处理 / 不用” poll. Only the original sender can accept this poll. For `@bot 处理一下 2 号机`, that sender can reply `查状态`, `申请启动`, or `取消` within five minutes.

Reply to a proposal with `为什么`, `暂缓`, `拒绝`, or `确认`. To confirm without quoting, use `@bot 确认 CT-SW-261202-1249` with the operation ID.

[View the research workflow](docs/design/chiller-plant-research-workflow.png) · [Editable draw.io source](docs/design/chiller-plant-research-workflow.drawio)

## Project modules

| Location | Responsibility |
| --- | --- |
| [src/whatsapp.js](src/whatsapp.js) | QR login, group selection, sender identification, quoted replies, and strategy delivery |
| [src/incoming.js](src/incoming.js) | Shared chat handler used by WhatsApp and the offline group-message replay |
| [src/plant.js](src/plant.js) | Phrase matching, approval state, duplicate-message handling, simulated commands, and telemetry |
| [scripts/demo.js](scripts/demo.js) | Local replay using the same plant logic as the WhatsApp adapter |
| [scripts](scripts) | CLI tools for strategy submission, demo replay, and language checks |
| [kb](kb) and [eval](eval) | Plant vocabulary, synthetic language cases, and evaluation tools |
| [test/plant.test.js](test/plant.test.js) | Checks for ambiguous confirmations, revisions, operator permissions, duplicate delivery, and state readback |
| [docs/design](docs/design) and [docs/reference](docs/reference) | Research workflow diagram and original project materials |

## Persistence and integration scope

Group mode persists proposal and approval records in a per-group SQLite database under `data/`. The WhatsApp session persists under `.wwebjs_auth/`. Session and database paths resolve from the project location. A sender can answer a pending clarification within five minutes even after a restart. Restart the process after a disconnect. Poll decisions and their outgoing acknowledgements are stored together so an interrupted acknowledgement can be retried. A crash after delivery but before acknowledgement bookkeeping can repeat a receipt. Command execution is deduplicated by operation. The bot checks its WhatsApp connection every 30 seconds. It can recover unquoted chiller-decision questions from the latest 30 messages within ten minutes, starting at first activation. Equipment requests and votes are excluded from this recovery scan.

The simulator updates its own telemetry when it accepts a command. Live equipment control is a future integration point.

## Upstream references

The WhatsApp adapter uses the client, local authentication, and message events from [whatsapp-web.js](https://github.com/pedroslopez/whatsapp-web.js). The approval flow draws on [LangGraph's human-review examples](https://docs.langchain.com/oss/python/langgraph/interrupts) and stores pending operations directly in SQLite.

## Strategy approval modes

Mention the bot and send `改模式` or `改权限` to open the mode picker, `改到自动批准` to select a mode directly, or `当前模式` to check it. The default is **手动批准** (confirm each proposal). **自动批准** automatically approves the demo rule for starting unit 2. **完全权限** automatically approves supported simulated strategies. Each change applies to future strategies in that group. An unanswered mode picker closes after ten minutes.

## Development resources

- [Intent evaluation](eval/README.md) — Promptfoo, DSPy, and local Langfuse traces
- [Language glossary](kb/language.json) — equipment terminology and clarification cues
- [Tests](test/) — approval, expiry, outbox recovery, mentions, and clarification

## Submit a strategy from a local backend

After the simulator has initialized a test group, a trusted local process can
submit one JSON object on stdin. Set `TEST_GROUP_ID` to the same group used by
the WhatsApp adapter. The following example generates a proposal valid for
five minutes. Save the payload and reuse it unchanged when retrying.

```sh
node -e "console.log(JSON.stringify({id:crypto.randomUUID(),unit:2,action:'启动',reason:'Simulated load forecast',expiresAt:new Date(Date.now()+300000).toISOString()}))" > /tmp/chiller-proposal.json
npm run strategy:submit < /tmp/chiller-proposal.json
```

The producer records the strategy and its outbound notification in the group
database. The running adapter picks up the notification on its next poll cycle.
The group approval mode at submission determines whether a simulated command
requires confirmation. Supported actions are `启动` and `停止` on units 2 and 3.
Only starting unit 2 qualifies for the demo auto-approval rule. A duplicate ID
with different data is rejected. Submission requires local filesystem access
to the simulator database.

## Read-only InfluxDB queries

For a Flux-enabled InfluxDB v2 server, create a local `.influx.env` in the
repository root. Set INFLUX_URL, INFLUX_TOKEN (bucket read permission),
INFLUX_ORG and INFLUX_BUCKET. Run `npm run influx:query` to verify bucket
access and list recent measurements. For point reads, also set
INFLUX_MEASUREMENT, INFLUX_FIELD, INFLUX_UNIT_TAG and the corresponding
INFLUX_UNIT_2 or INFLUX_UNIT_3 tag value. Run `npm run influx:query -- 3`
or mention the bot and send `查 InfluxDB 3 号机`. The reply contains the raw
field value and timestamp. Group queries read power and run feedback separately and flag missing or stale points. Group approvals are recorded without issuing equipment commands. The offline demo uses a separate in-memory simulator.
Configuration is loaded on each explicit InfluxDB query.
