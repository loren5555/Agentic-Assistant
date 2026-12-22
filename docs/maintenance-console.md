# Assistant maintenance console

Start or restart the updated service once:

```bash
uv sync
uv run python -m assistant serve
```

Open **http://127.0.0.1:8765/**, using the configured port. The console shares the
existing local service; it uses local assets and requires no account, frontend build
or additional server. For another computer, use the SSH forwarding instructions in
[local service](local-service.md).

## Console views

| View | What to inspect | What to do |
| --- | --- | --- |
| 运行概览 | Research items awaiting action, saved outputs, blockers, focused paper leads and upcoming jobs | Open a saved execution, a Notion item or a paper |
| 任务编排 | Desired schedules, enabled/synchronized state, next runs and available workflows | Create/edit/pause/enable/delete a recurring plan or submit one run |
| 执行记录 | Saved inputs, evidence, decisions, feedback, outputs, errors and business steps | Open an Agent invocation, filter the list, resume or cancel, or inspect terminal records before deletion |
| Agent 调用 | Recorded instructions, inputs, model responses, tool calls and business outputs | Choose an invocation and round, or return to its business step |
| 统计分析 | Execution activity and model usage | Explore token use, cache reads and recorded usage by model |

## Follow a research item through an execution

1. In **运行概览 → 研究事项**, look for the named item and its recorded reason under **待我处理**, **成果可查看** or **异常与阻塞**. The displayed date comes from saved records. Open Notion to check the latest state, approve work, leave feedback or accept a result.
2. Choose **查看执行** where available. The drawer shows the subject, saved events in execution order and links to business steps. The step tree groups checkpoints by their recorded workflow and places child workflows under their invocation when it is visible. Expand a branch or choose **查看这一步** from an event to reach the step and read its **工作报告**. Open **技术记录** for saved step details and **Agent 调用** entries where available.
3. Choose **调用输入**, a numbered round or **调用结果**. Open a tool entry to read its captured arguments and result. The tool definitions show what was offered. **实际工具调用** shows actions recorded during that round. Use **查看所属步骤** to return to the execution. Within the round list, use the arrow keys, Home or End to select a record.

Expand **调用时间、来源与用量** for the invocation's duration, recording source and token use.
The result view labels model responses, Agent business output and saved workflow
results separately. Older records may contain only a summary. Fields marked **未记录**
have no available value. Codex CLI records may expose its input and observed events
while the provider's full request or tool definitions are unavailable. The console
reads saved records when you open a trace.

The console's **你可能关心** reads the last saved focused edition. It shows the Shanghai edition
date, marks earlier editions **往期**, and identifies source failures. Open a paper
or its Idea from the card, or copy the paper link to your capture workflow.
[Set up the Notion Dashboard and Idea watches](../README.md#follow-an-idea-for-focused-research-articles).

In an execution of daily recommendations, **确定本次检索重点** shows the recorded interests,
coverage gaps and search directions. **Pool Editor** prepares Chinese browsing
text and matches directions to the tag catalog. **Recommender** ranks candidates
and assesses evidence. **Evidence Reader** supplies material for both assessment
and writing. **准备推荐文章的写作证据** reports whether it reused the first reading,
obtained more evidence or kept the first reading after an unsuccessful attempt.

For each watched Idea, **检查可复用的追踪结果**
indicates whether the assistant reused a previous search. **确定主线追踪范围**
shows the optional public topic and prior searches. **追踪 Idea 的研究进展**
shows the Idea title, mode, reported public queries, channels, candidates and
failures. These reports omit the private research excerpts. **保存 Idea 论文简报**
lists previously recommended and already processed papers under **正常跳过的重复候选**,
separately from evidence gaps and failed stages. **核验 Notion 简报** distinguishes
a verified summary, an optional summary skipped for an inline database and a
failed update. **同步简报归档** reports Feed publication separately.
Executions that used a separate
topic extraction or planning step still show that step from saved checkpoints.

## Arrange daily jobs

1. Open **任务编排 → 新建计划**, or choose **安排计划** from the workflow catalog.
2. Select a workflow and repetition: daily, weekly, monthly, hourly or custom cron.
   Monthly presets offer days 1–28; custom cron can express other dates.
3. Set the execution time and time zone. Preview lists the next five instants in
   that time zone. The overview and schedule-list next-run timestamps use your browser's
   local time, explicitly labeled in the UI.
4. Save and apply. The plan starts producing jobs when its next scheduled time arrives.
   Use **运行一次** for an immediate submission; editing a plan does not execute it.

One plan is stored per named workflow. Cron can express several trigger times, such
as `0 0 7,19 * * *`. This console arranges existing workflow entry points; those
workflows continue to own their component sequencing and human-review rules.

## Configuration and live synchronization

The console shows the [effective schedule table](local-service.md#configuration-and-shutdown).
When the service inherits the shared plan, the first edit saves the complete
edited table under `runtime.schedules` in the private YAML. Later edits update
that table. Deleting the last plan leaves `schedules: {}` for manual operation.
Remove the key to inherit the shared plan again. The console replaces the private
file atomically and keeps provider settings and credentials out of the browser.

```yaml
runtime:
  schedules:
    organize-papers:
      cron: "0 0 8 * * *"
      timezone: Asia/Shanghai
      enabled: true
    organize-articles:
      cron: "0 0 9 * * 0"
      timezone: Asia/Shanghai
      enabled: false
```

A compact string such as `organize-papers: "0 0 8 * * *"` means enabled, in
Asia/Shanghai. Browser saves use the full form so pause state survives restarts.

Changes apply immediately through DBOS APIs. Startup also synchronizes desired
configuration. Removing a plan removes its Assistant-owned DBOS schedule, preserving
accepted executions and history. No automatic backfill is enabled. Unchanged plans
retain their firing metadata.

After manually editing the YAML, click **同步配置** to apply it without restarting.
The panel shows mismatches as **待同步**, including scheduler entries awaiting removal.
If configuration is saved but DBOS synchronization fails, the API reports that split
explicitly; **同步配置** retries the saved desired state. Stale forms are rejected by
revision checking so they cannot silently overwrite newer edits. Reopen the editor
when another browser or a local edit changed the configuration.

An in-progress schedule trigger may already have submitted a job when you pause or
delete its plan. Existing jobs continue. Pausing controls future triggers; cancelling
an execution is a separate operation. Provider/model/service-port changes still need
service restart.

## Inspect and clean up execution

Use **执行记录** to search and filter. **查看 / 清理错误记录** selects all-time ERROR
and MAX_RECOVERY_ATTEMPTS_EXCEEDED records, including children. Select individual
records or the current page, up to 50 per maintenance request, then preview deletion.

The preview lists allowed records and protection reasons. Deletion removes selected
DBOS execution records and their checkpoints. Child records remain unless explicitly
selected. Active Workbench owners, referenced checkpoints, active dependencies and
shared successful recommendation caches are retained. A changed preview requires
review again. No Notion page, source material or business-index record is deleted.

**恢复执行** uses the existing code-version guard and durable recovery queue.
**取消任务** targets that execution only. An already-running external call may return
before cancellation takes effect at subsequent DBOS boundaries; children are not
cancelled recursively. No button rewrites a saved result to pretend execution succeeded.

DBOS SUCCESS describes function completion. A successful proposal workflow may still
be awaiting human approval in Notion; inspect the saved result for business state.

## Where to change the console

The UI uses native browser modules under `src/assistant/runtime/service/web/`:
`overview.js`, `schedules.js`, `executions.js` and `agents.js` correspond to the
main console views. `heatmaps.js` and `usage.js` render the statistics.
`app.js` owns navigation and refresh. `ui.js` provides shared controls and the
local API client. `index.html` contains the layout and forms, with styles in local CSS.

`runtime/service/scheduling.py` owns online configuration/scheduler synchronization.
`monitoring.py` reads saved executions, `metadata.py` isolates read-only system-table
queries, and `administration.py` owns explicit execution maintenance. Business
workflows remain in their existing task and step modules.

Open a schedule row for its time zone, Cron expression, upcoming runs and
maintenance actions. Press Escape to close an open detail sheet.
