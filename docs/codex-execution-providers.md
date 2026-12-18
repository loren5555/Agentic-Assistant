# Codex investigation, writing and planning

Codex is the default Writer. To override selected roles or models, add the
relevant keys to your private YAML. This example uses Codex for all three roles.

```yaml
providers:
  investigator: codex
  writer: codex
  planner: codex

codex:
  executable: codex
  investigator_model: gpt-6.2-sol
  investigator_effort: high
  investigator_timeout_seconds: 300
  writer_model: gpt-6.3-astra
  writer_effort: medium
  paper_writer_effort: high
  writer_timeout_seconds: 300
  writer_web_search: true
  planner_model: gpt-6.2-astra
  planner_effort: high
  planner_timeout_seconds: 300
```

Use model IDs available to the signed-in CLI account. The shared runner uses
saved ChatGPT authentication, isolated temporary directories, structured result
files and CLI event telemetry. It stops the subprocess on cancellation or timeout.

| Capability | Input | Output and next owner | Tools |
| --- | --- | --- | --- |
| Investigator | Question and current supporting material | Sourced investigation report to the calling workflow | Public web research |
| Writer | Commission, supplied evidence, human instruction and existing manuscript | Manuscript to the existing review/Publisher flow | Public source checks, original figures and interactive illustrations within scope |
| Planner | Approved planning task and source material | Execution plan or blocking questions to Workbench | Public web research for prerequisites |

Writer uses the [same source-checking policy](../README.md#writer-source-checks)
as the local provider. The Codex CLI receives live web search only for eligible
commissions. Set `codex.writer_web_search: false` to disable it for all Codex
writing. Writer reports any missing evidence that prevents delivery.
`paper_writer_model`, `paper_writer_effort`, `feed_writer_model` and
`feed_writer_effort` optionally override the general writing settings.

For a full paper, knowledge entry or feed article, `tools.writer` controls two
optional MCP tools. `read_figures` needs permission to consult public sources.
It looks up the original figure and caption on arXiv and checks the image URL.
`illustrate` sends a self-contained brief to Codex Illustrator, which works
offline from the supplied material. It returns a figure reference and browser
observations. Writer can request a revision before returning the manuscript.
Each writing session owns its temporary files. Publisher receives the referenced
results with the article. Check the Writer call in **Agent 调用** for the tools
actually used.

Selecting `illustrate` in `tools.writer` authorizes that private MCP tool to
run during unattended writing. The runner sets the [per-tool approval mode](https://developers.openai.com/codex/mcp/)
for that invocation only. Each commission can consume Codex subscription
quota. To keep only original figures, set `tools: {writer: [read_figures]}`
in the private override. To disable both tools, set `tools: {writer: []}`.
The CLI's public web search has its own switch.

The base deadline is `codex.writer_timeout_seconds` (300 seconds). A commission
with `illustrate` available shares an extra `codex.illustrator_timeout_seconds`
plus 45 seconds across all figures and revisions, for a default total of 645
seconds. Configure the drawing model and reasoning effort with
`codex.illustrator_model` and `codex.illustrator_effort`.

Planner describes operations for later approval. Local repository inspection and
experimental execution belong to a separately authorized worker.

Organizer, Proposer, Router, Curator and Recommender keep their existing selections.
The Codex experiment worker requires a qualified plan; it is not a replacement
for the general `worker: local` plugin. Reconciliation policy is unchanged.

Configuration is loaded when the execution service starts. After applying a provider
change, restart the service at an appropriate point; DBOS may recover unfinished
work on startup and retains its application-version checks. This implementation
does not automatically restart the service or replay tasks.

For manual acceptance, approve a focused investigation, writing or planning proposal
in Workbench and run `uv run python -m assistant run process-workbench`. Confirm the
logs identify `provider=codex` and the expected component, then inspect the result.
Planning returns a plan for review; it does not execute the proposed experiment.
Select `local` for an individual capability to use its existing implementation.
