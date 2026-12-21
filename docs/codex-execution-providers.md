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
| Writer | Commission, supplied evidence, human instruction and existing manuscript | Manuscript to the existing review/Publisher flow | Public source checks, original figures and static or interactive illustrations within scope |
| Planner | Approved planning task and source material | Execution plan or blocking questions to Workbench | Public web research for prerequisites |

Writer uses the [same source-checking policy](../README.md#writer-source-checks)
as the local provider. The Codex CLI receives live web search only for eligible
commissions. Set `codex.writer_web_search: false` to disable it for all Codex
writing. Writer reports any missing evidence that prevents delivery.
`paper_writer_model`, `paper_writer_effort`, `feed_writer_model` and
`feed_writer_effort` optionally override the general writing settings.

For a full paper, knowledge entry or feed article, `tools.writer` controls two
optional MCP tools. `read_figures` needs permission to consult public sources.
It looks up the original figure and caption on arXiv and checks the image.
For a verified SVG, Firefox attempts to render a PNG offline with scripts disabled.
If rendering fails, the article can still cite the original figure.

`illustrate(commission, attachments=None, format="auto")` asks Codex Illustrator
to draw a figure. The commission explains what the reader should understand.
The default lets Illustrator choose the format. Use `static` for a fixed
comparison or `interactive` when the reader should vary a parameter. Both
use [Firefox](../README.md#install-and-configure) to render a PNG. For interactive
figures the checks also exercise a control and reset it. Writer receives
the PNG, observations and a reference. It can inspect the result, request
a revision or omit the figure. A session allows four calls including retries
and at most two distinct illustrations. These checks cover rendering and
interaction. The Writer still needs to compare labels, quantities and claims
against the evidence.

Each optional attachment carries `kind`, `value` and, for files, a plain
filename in `name`. Supply content directly without local paths.

| Kind | Value |
| --- | --- |
| `text` | Excerpt or context |
| `url` | Public HTTP(S) reference when Writer web search is permitted |
| `image` | Base64 PNG or JPEG |
| `file` | UTF-8 text for TXT, MD, CSV, TSV or JSON, or a base64 PDF |
| `source_figure` | Exact marker for an original image with a raster preview from this session |
| `preview` | One illustration marker from this session. A successful revision replaces the figure under that marker. |

A call accepts up to eight attachments, including up to four images or
image references. Each binary may be up to 2 MiB. Text including metadata
is limited to 120,000 characters. PDF extraction reads only the text on
the first eight pages using the optional system command `pdftotext`
(Poppler). Supply excerpts or screenshots for scanned pages or if that command
is unavailable. When private attachments accompany public links, Illustrator
looks up the links separately and draws with web search disabled.

Each body marker must occupy its own line. Unresolved body references block
delivery. Publisher uploads PNGs as Notion images and interactive HTML as embeds.
For Research Feed, Writer selects a cover independently. It can reuse a verified
original paper figure, a static drawing or an interactive figure's initial view,
including a figure used only on the card. If the choice is unavailable, Writer
tries the first usable figure in reading order. If no cover is available and
no drawing call has been made, an enabled Illustrator can make one static
illustration for Writer to review within the remaining time.

Publisher fills only empty covers and reads the result back from Notion. When
no usable cover is available, the article can go out with a warning. See
**发布每日推荐** for the cover result, figure sources and drawing failures.
Check **Agent 调用** for the tools used by Writer.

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
