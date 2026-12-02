# WhatsApp Chiller Plant Agent

The configured WhatsApp group can review Hotel ICON operating recommendations, check plant observations, record operator feedback, and approve proposals. The offline demo uses two simulated chillers. Group mode uses read-only plant data. Set DEEPSEEK_API_KEY in the local .env to enable the optional natural-language classifier.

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

`H…` 标识一条不可变的 Hotel ICON 推荐。超过一小时、或有更新策略后，旧建议仅供回放。群成员可分别记录设备反馈和审批结果。审批不向现场设备发令。原有 `S…` 单机申请沿用原审批和投票策略。

### 单机启动的只读检查

群内提及助手发送 `开启二号机` 或 `启动 3 号机`。助手先检查最近一小时的运行反馈、功率、自动模式、CE 和两路 TFALM。仅在检查通过后提供确认投票。文字或投票确认后重读现场数据。改机号会触发新机组的预检。自动模式下的单机启动策略也要通过登记前的检查。

本项目沿用交接代码的 10 kW 功率判断线、20 分钟最短停机时间及数据中断阈值。运行反馈与功率都需要覆盖至少 20 分钟的停机样本。缺测、过期、序列冲突、运行中、故障或手动模式均拦截本次申请。检查结果和点位时间随操作编号写入群数据库，引用回执问「为什么」可查看最近一次检查。样本之间的状态变化仍可能漏检。

检查通过且确认后，单机申请记为「已登记启动意向（联锁待核实）」。水流、泵阀联锁和检修锁定仍须由现场或 BMS 核实。整个流程只读现场数据。Hotel ICON 整组策略审批单独记录建议的接受或拒绝。

### 更新分析数据

在本地 `.influx.env` 配置只读连接及 `INFLUX_MEASUREMENT`。以下命令分别计算策略与预测、运行告警检查、检查冷却塔，并把结果写到项目的私有目录。

```sh
npm run hotel -- recommend
npm run hotel -- warnings
npm run hotel -- towers
npm run hotel -- replay 最新策略
```

已导入点表并配置 Python 和 InfluxDB 时，连接群后会自动刷新分析数据。可在 `.env` 用 `HOTEL_ICON_ANALYTICS=0` 关闭或用 `1` 显式开启。推荐按小时计算，告警和冷却塔按十分钟窗口检查。窗口内成功的调度任务会去重。设 `HOTEL_ICON_NOTIFY=1` 开启新建议的主动群提醒。未开启时仍可主动查询和回复。也可以让 `HOTEL_ICON_RUNTIME` 指向已有后端的运行目录，从那里读取新记录；已有计算进程时保持本项目的调度关闭。

要接入已有节能日报，运行 `npm run hotel -- savings --date YYYY-MM-DD --report-dir /path/to/day-output`。接受师姐产出的汇总 CSV、自检表、两张报告图和同日工作簿。缺少完整报告时群助手会显示待复核。交接包没有生成原始节能核算表所需的完整计算程序。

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

## Try the three interactions

The Chinese examples below are literal inputs.

| Group interaction | How it works |
| --- | --- |
| Single-account demo | Type `@bot 查询 2 号机`, or use a supported shortcut directly. Idle chatter and messages addressed to another person stay quiet. |
| Field group, new request | Select the bot through the WhatsApp member picker. An unmentioned standard query, start, stop, or report request can trigger a five-minute “需要助手处理 / 不用” poll. With AI enabled, polite wording can also be recognized. |
| Field group, follow-up | Reply directly to a recorded bot proposal or its approval poll to ask why, revise the target, or confirm. Roles and the original approval requirements still apply. |
| Unclear intent | Send `@bot 处理一下 2 号机` in the demo, or use a native mention in the field group. The same sender can reply `查状态`, `申请启动`, or `取消` within five minutes. |

Only the original sender can accept the intervention poll. Acceptance resumes the request with their role. A start or stop still creates a separate approval proposal. A vote for “不用” quietly closes the question.

[View the chiller plant research workflow](docs/design/chiller-plant-research-workflow.png) · [Editable draw.io source](docs/design/chiller-plant-research-workflow.drawio)

| Interaction | What to do | Expected result |
| --- | --- | --- |
| Issue a command | Send `启动 2 号机` (start unit 2). Quote the bot's proposal and reply `确认` (confirm). | The bot creates a pending operation, then reports the simulated result after confirmation. |
| Review a strategy | With unit 2 stopped, type `strategy` in the **running process terminal**. In WhatsApp, quote the proposal and ask `为什么` (why), then quote the proposal again and send `改成 3 号机` (change to unit 3). | The bot explains the recorded rationale and issues a replacement proposal. Quote the replacement to confirm it. |
| Query the plant | Send `查询 2 号机` (check unit 2) or `报告` (report). | A unit query returns its simulated state and sample time. A report returns both unit states and the cumulative command count. |

Use `暂缓` to hold a proposal or `拒绝` to reject it. To confirm without quoting, send `确认 Sxxxxxxxx`, replacing the placeholder with the operation ID from the bot. To stop a running unit, send a command such as `停止 2 号机` and confirm the resulting proposal.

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

Group mode persists simulated plant records in a per-group SQLite database under `data/`. The WhatsApp session persists under `.wwebjs_auth/`. Session and database paths resolve from the project location. A sender can answer a pending clarification within five minutes even after a restart. Restart the process after a disconnect. Poll decisions and their outgoing acknowledgements are stored together so an interrupted acknowledgement can be retried. A crash after delivery but before acknowledgement bookkeeping can repeat a receipt. Command execution is deduplicated by operation. Offline chat messages are not replayed.

The simulator updates its own telemetry when it accepts a command. Live equipment control is a future integration point.

## Upstream references

The WhatsApp adapter uses the client, local authentication, and message events from [whatsapp-web.js](https://github.com/pedroslopez/whatsapp-web.js). The approval flow draws on [LangGraph's human-review examples](https://docs.langchain.com/oss/python/langgraph/interrupts) and stores pending operations directly in SQLite.

## Single-account confirmation test

In single-account mode, type `@bot 查询 2 号机` to address the bot explicitly.

Run `WA_SELF_TEST=1 TEST_GROUP_NAME=aafcp-testing WA_SHOW_BROWSER=1 npm start`.
From the linked account, send `启动 2 号机` in the test group. Select
`确认操作` (confirm) or `取消操作` (cancel) on the poll. New proposals
expire after ten minutes. The demo reads current poll selections roughly
every five seconds and processes each poll once. Withdrawing a selection
after the bot has processed it does not reverse the outcome. To confirm
by text, send `确认 Sxxxxxxxx` with the actual operation ID.

## Strategy approval modes

Send `改模式` or `改权限` to open the mode picker, `改到自动批准` to select a mode directly, or `当前模式` to check it. The default is **手动批准** (confirm each proposal). **自动批准** automatically approves the demo rule for starting unit 2. **完全权限** automatically approves supported simulated strategies. Each change applies to future strategies in that group. An unanswered mode picker closes after ten minutes.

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
field value and timestamp. Group status and report queries read InfluxDB power points. Run/stop feedback is unverified. Group approvals are recorded without issuing equipment commands. The offline demo uses a separate in-memory simulator.
Configuration is loaded on each explicit InfluxDB query.
