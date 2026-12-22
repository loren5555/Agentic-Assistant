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
  illustrator_timeout_seconds: 600
  illustration_budget_seconds: 3600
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
A Focused Feed commission disables general web search and can explicitly
authorize figure retrieval for the verified paper through
`WritingRequest.figure_sources`. The tool checks the arXiv identifier and
version before downloading. Other papers, arbitrary URLs and public searches
by Illustrator remain unavailable. The global `writer_web_search: false`
switch and the tool selection still take precedence.

`illustrate(commission, attachments=None, format="auto")` asks Codex Illustrator
to draw a figure. The commission explains what the reader should understand.
The default lets Illustrator choose the format. Use `static` for a fixed
comparison or `interactive` when the reader should vary a parameter. Both
use [Firefox](../README.md#install-and-configure) to render a PNG. For interactive
figures the checks also exercise a control and reset it. Writer receives
the PNG, observations and a reference. It can inspect the result, request
a revision or omit the figure. Writer plans text and figures together. A full
Feed article calls for one cover and at least two distinct figures in the
body, typically three or four. Writer chooses their purpose, format and
placement. A body figure can also serve as the cover.

Each article allows up to seven newly commissioned figures, including any
standalone cover and drawings the Writer later omits. The ten-call limit
includes failures and revisions. A successful revision replaces its original
without consuming a new figure slot. Verified paper figures count toward the
body target and use a separate allowance of three `read_figures` calls.
The browser checks rendering and interaction. Writer still needs to compare
labels, quantities and claims against the evidence.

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
tries the first usable figure in reading order. When the cover is missing
or fewer than two different body figures remain, an illustration-enabled
Writer gets one more review within the same article budget. It can inspect
available previews, commission more figures and add verified figures with
captions after existing paragraphs. The review preserves the original text
and approved drawings. If it times out or fails validation, the original
article remains available. When evidence or artwork is insufficient,
the article report leads with a warning, the figure count and the reason.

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

The base deadline is `codex.writer_timeout_seconds` (300 seconds). Enabling
`illustrate` adds `codex.illustration_budget_seconds` (3,600 seconds) once.
The default article deadline of 3,900 seconds covers both Writer turns,
all serial commissions, verification and revisions. Ten drawings at 270
seconds each leave 1,200 seconds for writing, verification and review.
Slower calls can exhaust the article deadline before the tool count limit.

Each drawing gets up to `codex.illustrator_timeout_seconds` (600 seconds)
for generation and any public reference lookup. The MCP call allows another
45 seconds for Firefox checks, startup and cleanup, for a default of 645
seconds per call. Configure the drawing model and reasoning effort with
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
