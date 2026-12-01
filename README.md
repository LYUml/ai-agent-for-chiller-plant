# WhatsApp Chiller Plant Demo

A WhatsApp test group can review operating recommendations, issue commands, and query two simulated chillers (units 2 and 3). Direct commands require operator confirmation. Strategies follow the group approval mode. Set DEEPSEEK_API_KEY in a local .env file to enable natural-language requests; the offline replay works without a key.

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
2. Stop the process, then run `TEST_GROUP_ID='YOUR_GROUP_ID@g.us' npm start` with the actual group ID. From a second account, mention the linked account in a message in that group. Copy the sender ID printed in the terminal.
3. Stop the process and restart with the sender authorized as an operator:

   ```sh
   TEST_GROUP_ID='YOUR_GROUP_ID@g.us' OPERATOR_IDS='YOUR_SENDER_ID' npm start
   ```

For multiple operators, separate the exact sender IDs with commas. On macOS, the adapter tries the standard Google Chrome installation. Set `CHROME_PATH` to select a different browser executable.

## Group roles and independent approval

Unlisted group members are **viewers** (只读权限) and can query status, reports,
and reasons. **Operators** (操作权限) can submit commands, record feedback and
edit their own pending requests. **Approvers** (审批权限) can also decide on
other people's requests and change the strategy approval mode. Existing
deployments should assign approvers explicitly before switching to this version.

Configure the WhatsApp process in the local .env file, then restart it:

```dotenv
OPERATOR_IDS=OPERATOR_ACCOUNT_ID
APPROVER_IDS=APPROVER_ACCOUNT_ID
SECOND_APPROVAL_ACTIONS=stop
```

Use actual sender IDs and separate multiple entries with commas. The demo
default requires a different approver for a manual stop. Use `start,stop`
for both actions, `start` for starts only, or an explicitly empty value for
neither. Other direct commands still require confirmation. A protected request
cannot be approved by its requester or anyone who edited it, including an
approver. The rule is recorded when the request is created. A vote from an
ineligible account leaves the request pending. Strategy approval mode does
not bypass the manual command policy. Single-account mode uses one identity
and therefore cannot supply a second approver. Run
`node --test test/access.test.js` for the simulated multi-account walkthrough.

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
