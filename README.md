# Agentic Assistant

A personal research assistant with Notion inputs, human-reviewed work and reusable
knowledge outputs. The editable architecture is in [information-flow.drawio](information-flow.drawio).

## Releases and runtime state

The current release is **v0.3.0**, following the shared-intake diagram. See
[CHANGELOG.md](CHANGELOG.md) for changes, setup instructions and known limitations.
The pre-refactor implementation is preserved at Git tag **v0.1** (commit `ce8669e`).

Current runtime files live under **`runtime.directory/v2/`**. With the default configuration,
this is `data/assistant/v2/`. The v0.1 databases under `data/assistant/` are not migrated,
deleted or replayed. This also means old Workbench rows are not silently adopted by the
new workflow index. The runtime lock remains in the configured parent directory. One serve process
owns DBOS execution; CLI clients can submit and inspect tasks concurrently.

Setup adds unchecked source-consumption flags. Existing Notero entries are not
automatically imported from v0.1's local handled index: mark Agent Processed for old
sources you have already handled. Intake processes pending versions.

DBOS application-version checks remain enabled. Incompatible unfinished workflows
require explicit handling; the assistant does not silently clear them.

## Business flow

Each source has its own Processor. They produce the same SourceMaterial contract:

```text
Inbox / TODO / Notero / SimpRead / Papers / Feed / Interests
                         |
                  Source Processor
                         |
                Information Organizer ── reusable material → Curator → Writer → Publisher → Papers / Knowledge
                         |
                      Proposer
                         |
                  Router: select action
                         |
                  Writer: explain the decision
                         |
                     Workbench
                         |
                  Human approval
                         |
    Planner / Task Worker / Investigator / Writer / Direction Proposer
                         |
                Workbench result acceptance
                         |
                Curator → Writer → Publisher
                         |
          Papers / Knowledge / Ideas / Research Interests
```

Organizer understands input and possible outcomes; Proposer proposes execution or
clarification. Router selects one capability before an execution proposal is published.
Writer explains the decision in Workbench, including the proposed work and the
result to expect. The saved capability and approval scope govern execution.
After approval, the dispatcher uses that saved choice. Router returns only an action
identifier; each selected component prepares its own parameters and output.
Clarification proposals explain the missing user-owned information and ask focused
questions in Workbench with Status = Needs Input.
Workers consume one complete approved source snapshot containing
original content, supplements and prior work. They do not interpret Revision/Reject
statuses or select the next workflow.

Paper and article intake remain separate commands and separate processors. Their
organization and review contracts are shared with Inbox. For each source version,
Organizer decides independently whether material merits an archive and whether it raises
outstanding work. Curator identifies the specific work, its destination, reader and scope.
Writer receives the original source, any existing target page and the approved task or
accepted result when available. Paper notes keep the original title. Section headings
follow the reader’s questions so the contribution, motivation, method, results and
discussion are easy to find within the requested scope. Knowledge retains
the explanations, examples and reference material needed to use the page independently.
Publisher integrates each manuscript and preserves separate research discussions.
When both archival and a proposal apply, publication happens first. Proposer
receives the original material plus the verified archive link, summary and evidence level.
The source is acknowledged after all selected steps finish. Materials with no follow-up
can enter the library directly. Rejecting a follow-up leaves its source brief available.

A completed result can contain multiple typed artifacts. Explicit accepted products
are retained as submitted; otherwise Curator assesses whether reusable content exists.

Proposer and Curator can search Workbench and the configured research collections by
title or summary, then read a matching page. When another LaTeX clip arrives, Proposer
can refer to the earlier cheat-sheet proposal and identify what the new clip adds.
Curator can compare an accepted result with the published note before deciding what
to retain. Each source keeps its own approval history.

Trivial calculations can finish without producing knowledge.

## Install and configure

```bash
uv sync
```

The application reads [config.defaults.yaml](src/assistant/config.defaults.yaml)
first. Keep shared models, tool selections, limits and recurring plans there.
Create the Git-ignored `src/assistant/config.yaml` for your Notion token,
workspace IDs, optional AMiner key and any personal overrides. Use the field names
under `notion` in the defaults for the databases you use. For example, a partial
override can contain just these settings.

```yaml
notion:
  token: "YOUR_NOTION_TOKEN"
  assistant_page_id: "YOUR_ASSISTANT_PAGE_ID"
  inbox_data_source_id: "YOUR_INBOX_DATA_SOURCE_ID"
aminer:
  api_key: "YOUR_AMINER_KEY"
```

Only fields you specify override the shared defaults. Nested settings merge by
key, and a list replaces the entire inherited list. To disable the Writer's MCP
tools, set `tools: {writer: []}`. To run jobs manually, set
`runtime: {schedules: {}}`. A local schedule table replaces the whole plan.
Review the [service configuration](docs/local-service.md#configuration-and-shutdown)
before starting the scheduler. Keep private settings out of the shared file.

For `local` models (`openai-chatgpt:` or the older `openai-codex:`
prefix), sign in with ChatGPT for this personal app as the OS user who runs
`serve`. You can do this before configuring YAML or while the service is running.

```bash
uv run python -m assistant login codex
```

Complete the browser prompt. Eligible requests use your ChatGPT plan or credits.
[Manage usage](https://chatgpt.com/settings/usage) in ChatGPT settings. Assistant
stores its session in `~/.local/share/agentic-assistant/chatgpt/`. Keep that
directory private. If the panel requests sign-in, run the command again.
Plugins that launch the Codex CLI still require its separate `codex login`.

The provider selections are capability-based. Assistant code uses protocols; plugins
implement them. `local` reasoning uses PydanticAI. Codex router/investigator plugins
remain optional alternatives. The default Codex Collector explores interests and
tracks watched Ideas through Web search, arXiv and optional AMiner Daily Paper (rec5).
OpenReview is excluded from collection and reading. Cached candidates are read through an
independent DOI or source link when available; OpenReview-only entries are skipped.
The default Writer uses Codex CLI with `gpt-6.3-astra`, medium effort for Feed
and Knowledge and high effort for Papers. Set `providers: {writer: local}` in
your private file to use the PydanticAI implementation. For original illustrations sign in to the
Codex CLI and install the verification browser as the service user with
`uv run playwright install firefox`. Restart the service after changing configuration.

When drafting a full Feed, Papers or Knowledge article, Codex Writer can inspect
arXiv figures and commission static or interactive illustrations through MCP.
For example, ask for a diagram of how two methods route information, or a
slider that shows how a threshold changes the result. Illustrator renders
the figure in Firefox and returns a PNG preview and check results. Writer
chooses the role, format and placement of each figure. A complete recommendation
calls for a cover and at least two body figures, usually three or four. The
cover can reuse a body figure. The limit is seven new figures per article,
including any separate cover, and ten Illustrator calls including revisions.
Original paper figures count separately. By default each Illustrator call has
up to 600 seconds. All artwork shares a 3,600-second allowance in addition to
Writer's 300 seconds. A shortfall is reported with the article's visual details.
See the [writing settings](docs/codex-execution-providers.md)
for optional attachments and limits.

Notion shows static figures as images and interactive figures as embedded HTML.
Workbench shows a description until archival. A Research Feed cover can use an
original paper figure, a static illustration or the initial view of an interactive
figure. It can appear just on the card. Publisher preserves existing covers and
checks each newly uploaded cover. To display covers on cards, choose **Page cover**
as the card preview in your Gallery view. Assistant leaves the view settings
unchanged.

Prepare the assistant-owned schema explicitly:

```bash
uv run python -m assistant setup
```

Setup adds required fields/options but does not delete databases, process inputs,
approve proposals or execute jobs. Stop serve before setup. Setup does not launch
DBOS or recover tasks; it holds the runtime lock only while initializing schema.

### Choose MCP tools by role

Override individual lists in the top-level `tools` section of
`src/assistant/config.yaml` and restart `serve` for changes to take effect.
Each eligible invocation launches a private stdio server for its allowed tools.

```yaml
tools:
  worker: [calculate]
  collector: [search_arxiv, recommend_aminer]
  brainstorm: [search_arxiv, recommend_aminer]
  investigator: [search_arxiv, recommend_aminer]
  writer: [read_figures, illustrate]
```

These defaults show the allowed names for each role. Use `[]` to disable MCP
for a role, or keep just `[search_arxiv]` to restrict scholarly searches to
arXiv through MCP. Worker can calculate. Collector, Brainstorm and Investigator
can search public metadata. The Writer list applies to the Codex provider.
`recommend_aminer` requires an AMiner key and returns
rec5 suggestions. Commissioning a hosted AMiner report still requires the
separate approved Workbench action.

Both Collector modes can use the same scholarly tools, including during a
supplemental search. Public Web search is available separately through Codex.
Inspect the agent invocation in the execution panel to distinguish
available tools from actual calls. For example, an approved calculation can show
`calculate`, its expression and the returned number.

## Commands and daily use

Start the executor in one terminal (or under your IDE debugger):

```bash
uv run python -m assistant serve
```

Keep it running. Submit jobs from another terminal using the same `--config`:

```bash
uv run python -m assistant run propose-tasks
uv run python -m assistant run organize-papers
uv run python -m assistant run organize-articles
uv run python -m assistant run process-signals
uv run python -m assistant run reconcile-feedback
uv run python -m assistant run process-workbench
uv run python -m assistant run recommend-papers
```

| Job | Input | Output |
| --- | --- | --- |
| propose-tasks | Pending Inbox; elevated TODO | Inbox reading briefs where useful, Workbench proposals for follow-up |
| brainstorm-material | A new Papers, Knowledge or Idea research note | Exploration report and individually reviewable proposals |
| brainstorm-idea | A question in an active Idea | Exploration report with evidence, possible next steps and Workbench links |
| review-projects | Active Ideas or ongoing Projects and related records | [Research progress and source links](#resume-a-research-thread) in Projects, with a read-only preview option |
| organize-papers | Pending Notero records | Papers reading briefs and optional Workbench follow-up |
| organize-articles | Pending SimpRead clips | Knowledge or Papers briefs and optional Workbench follow-up |
| process-signals | Papers/Feed/Discovery Pool with Follow Up checked; explicitly pending Interests | Workbench proposals on the original records |
| reconcile-feedback | Revisions, unqualified results, rejections | Reopened source versions; closed old work |
| process-workbench | Approvals and qualified results | Executed results; accepted outputs |
| recommend-papers | Notion Recommendation Tags, optional likes, Discovery Pool and watched Ideas | Discovery cache, selected Research Feed edition, Idea articles and optional Focused Research Feed publication |

Every command and job has detailed `--help`. `--page PAGE_ID` on either organization
job reads one source without forcing duplicate publication.

### Project Steward

Project Steward reads current Notion Projects and their Tasks. It links relevant
material to a project, records evidence-backed changes in research progress, and
can open a project when the material supports a continuing goal. A Tasks row
represents a concrete action for the researcher and belongs to one Project.
When the researcher needs to make a decision, the execution detail shows
**待研究者决定**.

Grant the Notion integration access to both data sources, then set
`notion.projects_data_source_id` and `notion.tasks_data_source_id` in the same
configuration. The Tasks source needs its **Project** relation to the configured
Projects source. Setup validates the existing project and task fields, then
adds **Steward Key** for retry-safe writes and **Due Date** to Tasks when
missing. The steward sets a date when the source gives an explicit deadline in
`YYYY-MM-DD` format for the task. With serve stopped, initialize those two sources and then start
serve with the same configuration.

```bash
uv run python -m assistant setup --project-steward
uv run python -m assistant serve
```

Setup also adds three text properties to Projects. For a live Gallery, link
Projects and filter **Type** to **Research** and **Status** to **Active** or
**Planning**. Show **研究进展** and **下一步**, and hide **Steward Snapshot**.
A review with supporting records or an Idea seed updates these excerpts after
saving the full entry. Each excerpt is limited to 120 characters. Manual edits
to either field are preserved independently using the two fingerprints in
**Steward Snapshot**. Existing installations without these columns keep
recording reviews in the page body.

Leave both IDs empty to disable Project Steward. The service uses the
`codex.project_steward_model`, `codex.project_steward_effort`, and
`codex.project_steward_timeout_seconds` settings for the judgment.

Run `propose-tasks` to exercise the input trigger on a pending Inbox item or an
elevated TODO. Project Steward sees the Organizer interpretation and original
material. If it associates that input with a project and Proposer submits a
Workbench proposal, the project receives a link to the proposal while it awaits
review. The publication trigger runs after Publisher verifies a durable output
from intake or accepted Workbench work, including work recovered through
resolution. It receives both the publication link and its source lineage.
Routine Research Feed editions stay on their separate publishing path.

Open the workflow in the execution panel to see the project decision, any
limits on the context read, and saved links. If a project update fails, the
source remains pending or the accepted Workbench result awaits completion.
Use `resume WORKFLOW_ID` with the same application version and configuration
to recover from the failed step. DBOS reuses the confirmed publication and
any saved project plan.

#### Resume a research thread

Use an active Idea or an Active/Planning Project as a starting point. For example,
set `PAGE_ID` to the page ID of the Idea you want to revisit. Inspect the notes,
current projects, linked proposals and candidate sources first.

```bash
uv run python -m assistant run review-projects --preview --page "$PAGE_ID"
```

Preview reads Notion directly. It makes no model call, starts no job and changes
no records. Check the Workbench status and review fields alongside each link.
An open proposal describes work awaiting a decision. The preview also flags
shortened excerpts and limited catalog coverage. Without a page ID it samples
the catalog independently of the service's review rotation.

To have the configured Steward assess the evidence and update Projects, run
either command with `serve` running.

```bash
uv run python -m assistant run review-projects --page "$PAGE_ID"
uv run python -m assistant run review-projects
```

A batch rotates through up to two active Ideas and one ongoing Project from the
100 most recently edited pages of each collection. Use `--page` to reach an older
entry. Each review checks up to eight related records across configured Workbench,
Knowledge, Papers and Sparks sources. It uses title matches, source references
and recent BrainStorm proposals that cite the topic in their text. The configured
Codex model receives private excerpts with web search disabled. It can leave the
project unchanged, reuse a project or create one for a sustained Idea.

Look for **项目回顾** on the Project page. Each new entry records the current
understanding, supported progress and any next question. Selected materials are
linked on the page. Human notes and earlier judgments remain in place. Reviews
leave Tasks and proposal approvals untouched. A repeated evidence version reuses
the earlier decision (`reused` in the result). New Idea revisions, changes to a
Project's goal or title, and changed evidence can prompt a fresh decision.
An appended note alone does not start another review of that Project.

The shared plan schedules **回顾研究项目** for Saturday 11:00 Asia/Shanghai.
Use the maintenance panel to change or pause the review for this installation.

BrainStorm, Proposer and approved question investigations read short excerpts
from up to two related active projects through `ResearchContextProtocol`.
The default Notion reader uses project titles, goals and explicit project
references. It has no write methods and reads current records on each lookup.
AMiner deep research receives the approved question and deliverable only.
Switching the research context reader in `Services` leaves human Projects and
their maintenance workflow intact.

### Workbench review cycle

Each managed row represents one proposal version. Read **Status** first. The
assistant maintains it. Use **Human Review** to decide what may be done and
**Result Review** to assess what was delivered.

Start with the question or recommendation at the top of a new proposal. Check what
your approval authorizes now, especially when the proposed deliverable is a plan.
When earlier work needs a decision, look for what changed and how that affects
the existing result. If Writer is unavailable, the page uses the proposal details
directly. Existing pages keep their original text.

| Status and deliverable | Your decision | What happens on the next pass |
| --- | --- | --- |
| Open · execution proposal | Read the proposed action. Add reminders in Human Instruction and select Approved. | The executor delivers a result. Status becomes Executed and Result Review starts at Pending. |
| Open · retention proposal | Review the proposed text and destination, then select Approved. | Curator passes the approved work to Writer for reuse and Publisher for archival. |
| Open · scope or route needs changing | Describe the change in Human Instruction and select Revision Requested. | Feedback returns to the source. The old row becomes Superseded. The next intake proposes a new version. |
| Needs Resolution · decide how to continue | Open the linked work and review the suggested action. Select Resolve to accept it, optionally adding Human Instruction. Select Rejected to stop. | The next Workbench pass uses the retained draft or result and checks the current approval. A changed execution scope returns for fresh approval. |
| Open or Needs Input · abandon this proposal | Select Rejected in Human Review. | The row becomes Deprecated. This decision creates no new source version. |
| Needs Input · clarification | Answer in Human Instruction and select Revision Requested. | The next intake uses your answer to draft a fresh proposal. |
| Executed · ordinary result | Read Execution result. Select Qualified, or explain the shortcoming in Result Feedback and select Unqualified. | Qualified closes the row as Archived when an artifact is retained, otherwise Finished. Unqualified returns the result and feedback to the source for a fresh proposal. |
| Executed · plan | Read Plan for review and select Qualified when the plan is ready. | The plan row becomes Finished. A new execution proposal presents the confirmed plan for separate approval. |

An Executed row with Human Review = Approved and Result Review = Pending is
waiting for **your verdict on the result**. Further passes leave it waiting.
For a report delivered by another agent, see [Submitting work completed elsewhere](#submitting-work-completed-elsewhere).

The scheduled or manual `process-workbench` pass first reconciles feedback, then
handles approved proposals and qualified results. To advance it manually, run
`uv run python -m assistant run process-workbench`. After a revision, the original
input job picks up the new source version. Standalone `reconcile-feedback` runs
only the feedback stage.

When a proposal has Status = Needs Input, read its questions and answer in
Human Instruction. Set Human Review to Revision Requested to submit the answer;
Approved with a nonempty answer is also accepted. Run reconcile-feedback (or
process-workbench), then run the original source job. Reconciler combines the answer and available work into a current task
on the source, advances its version; the old Workbench item becomes Superseded.
The new proposal waits for fresh approval. An unanswered clarification stays waiting,
and repeating intake does not generate another proposal for the same source version.

Proposer asks for essential goals, private material or consequential personal choices.
Public facts and technical uncertainty belong to investigation; minor preferences
use stated defaults. Follow-up drafting receives the current requirements and reusable material
prepared by Reconciler. A new question should explain the new blocker it resolves. Executors
can return focused questions through the same Needs Input and feedback path.
Run setup after schema changes to add Needs Input and the Selected Action property.

### Submitting work completed elsewhere

You can deliver an existing report to an **Open** Workbench proposal for an experiment,
public or literature investigation, material organization, research-direction analysis or
general task. This also works for a report you prepared yourself.

1. On the execution proposal, paste the report and its evidence links under the level-two
   heading **External report** at the end of the page. For an older proposal, add this
   heading yourself. Include the main findings and limitations so the report can be
   reviewed without access to the other computer.
2. Set **Human Review** to **Submit External Result** and run
   `uv run python -m assistant run process-workbench`. Workbench records the supplied
   report as **Executed**, with **Result Review** pending. Submission uses no executor.
3. Review the saved result, set **Result Review** to **Qualified**, and run the same
   command to curate reusable findings. For a correction, use **Unqualified** and
   **Result Feedback** through the usual revision cycle.

For planning, the Planner produces the structured plan required for later execution.
Direct retention and daily recommendation keep their own publication workflows.

### Running an approved experiment

Request an experiment in Inbox or TODO. Review the Planner's protocol, mark the plan result
Qualified, then approve the execution proposal showing `run_experiment`. The signed-in
Codex CLI runs the approved protocol with its shell and file tools. Each approval has a
persistent working directory under `<runtime.directory>/v2/experiments/`; its path and
report are returned to Workbench for review. The Codex options `experiment_model`,
`experiment_effort` and `experiment_timeout_seconds` control this executor.

## Explore research connections with BrainStorm

Run setup with the service stopped to prepare the Sparks output collection. Start
serve again, then choose one of the commands below to select a starting point automatically.
To choose a specific page, append `--page` followed by its actual Notion page ID.
For a paper, copy the link to the individual page in Papers and use the final
32 hexadecimal digits of the page path, before any query string.

```bash
uv run python -m assistant run brainstorm-material
uv run python -m assistant run brainstorm-idea
```

To revisit a specific Idea with the latest library and web evidence, copy its Notion page ID and run
`uv run python -m assistant run brainstorm-idea --page "$IDEA_PAGE_ID" --refresh`.
Each new submission starts a new round. Reusing the printed request ID retries that same round.
Both BrainStorm commands support this option. Scheduled runs continue to skip explored revisions.
After a project review, use `--refresh` to reconsider an unchanged seed with the
latest project context. A project edit alone does not resubmit prior proposals.

BrainStorm gives Codex the selected research note and a bounded selection of
library history, with web search available for public evidence. The report keeps
findings, evidence, candidate items and limitations. Proposer reads it once and
can group related findings, leave observations in the report, or submit separate
decisions. The CLI returns the report even when there are no proposals. A run
from the maintenance panel also appears in execution history.

In Workbench, approve a specific retention proposal to keep a research lead in
Sparks, adopt a project in Ideas, or add a finding to the named Idea. Run
`process-workbench` to apply the decision through Curator, Writer and Publisher. An
investigation or experiment proposal follows its own execution and result review.
A revision reopens that proposal's underlying candidate. Run `propose-tasks` to
draft its next version.

Omit `--page` to let the workflow select an eligible seed. The two jobs can be
scheduled independently in the maintenance panel. Each mode records which seed
revision has completed, including explorations that produced only a report.
Each scan checks recent edits first, then resumes a bounded window of older
pages. Pass a page ID to inspect a specific item outside this window.

For Idea mode, put the question in an `Open Questions` or `Research Question`
text property or Markdown section (also `待解问题` or `研究问题`), or write a
question ending in `?` or `？` in the page. When the project has a status column,
mark it active, for example `Active`, `In progress` or `进行中`. Material mode
also recognizes `Research Log`, `Research Notes`, `Findings` and `Experiment Log`
properties or sections (including `研究日志`, `研究记录`, `研究发现` and `实验记录`).
Publisher's most recent appended research finding can serve as the next seed.

## Plan, review and execute

The plan action selects Planner when a concrete design should be reviewed before
the operations it describes. Approving this proposal authorizes planning. Planner
returns steps, inputs, parameters, resources, budget, stopping conditions and acceptance
criteria to Workbench as an Executed result, with Result Review = Pending.

Set Result Review to Qualified and run process-workbench. The confirmed plan is
recorded in the original source current task as a new source version; the planning item
becomes Finished. The command then drafts and routes a separate execution proposal.
That proposal displays the confirmed plan and waits for fresh approval. It receives
an execution capability, rather than selecting plan again. Workers receive the
accepted plan with its parameters and limits. Actual execution remains bounded by
the tools and resources available to the selected component.

For plan changes, set Result Review to Unqualified and provide Result Feedback;
the normal feedback path prepares a revised source for another proposal. A rejected
planning proposal is Deprecated without calling Planner.

If new-proposal drafting fails after plan acceptance, the source remains pending.
Run its normal input job to recover the saved intake operation. Existing v0.2.0
proposals without a pre-reviewed route require Revision Requested and resubmission
before execution. Completed results retain their normal acceptance path.

## Source fields and queue ownership

Processors preserve original page bodies and plugin-owned metadata. Shared fields:

| Field | Meaning |
| --- | --- |
| Agent Version | Semantic source version, default 1 |
| Agent Feedback | Current effective human requirements |
| Agent Task | Current objective, requirements, reusable material and any qualified plan |
| Agent Feedback Key | Receipt preventing duplicate application of the latest feedback |
| Agent Processed | This source version has been submitted successfully |
| Agent Archived | SimpRead's visible intake acknowledgement |
| Agent In Papers | Notero has successfully produced a Papers output |
| Interested | Optional reading preference; creates no proposal work |
| Follow Up | Explicit request for a Paper or Feed item to enter proposal intake |
| Agent Pending | Explicit research-interest request for normal intake |

| Source | Selection and acknowledgement |
| --- | --- |
| Inbox | Status != Archived; acknowledge as Archived |
| TODO | Status = elevated; acknowledge as handled |
| SimpRead | Agent Archived unchecked; check after intake completes |
| Notero | Agent Processed unchecked; check after intake completes |
| Papers | Follow Up checked |
| Research Feed | Follow Up checked |
| Discovery Pool | Follow Up checked, independently of preference Feedback |
| Research Interests | Agent Pending checked; clear after proposal submission |

Reopening Inbox/TODO/SimpRead's native queue after it was consumed creates a new
source version. This is not discarded merely because a prior version was processed.
For Notero or preference inputs, explicitly advance Agent Version and clear Agent
Processed to request a new manual pass, or use Workbench feedback.

A successful source acknowledgement means intake finished, not that the proposal
was approved or that all downstream work is finished.

## Feedback is new input

Task Reconciler composes the current objective, human requirements and reusable
material. The workflow saves this replacement and reopens the original source for
ordinary intake.

| Human decision | Source effect | Old Workbench task |
| --- | --- | --- |
| Answer submitted on Needs Input | Integrate the answer into the current task; version +1; reopen | Superseded |
| Qualified planning result | Record accepted plan; version +1; submit a new execution proposal | Finished |
| Revision Requested | Replace the current task using feedback; version +1; reopen | Superseded |
| Unqualified | Prepare remaining work with reusable results; version +1; reopen | Superseded |
| Rejected | No new input version | Deprecated |
| Qualified | Curate and publish useful accepted outputs | Archived, or Finished when nothing is retained |

The original text remains intact. Reconciler prepares a complete current task from
the reviewed scope, completed work and human feedback. DBOS checkpoints that task
before the source adapter replaces Agent Task and Agent Feedback. The feedback
receipt, task, version and queue state share one property update. Retrying a lost response
does not apply the same feedback twice. New source versions enter the ordinary source workflow; the current intent determines
whether to archive, propose outstanding work, or finish. Previous reports remain in
Workbench and DBOS. On the next feedback update, a legacy Agent History property is
cleared after its input has been captured in the durable workflow.

Source and live human authorization are checked before result writes and publication.
An old approval does not authorize a changed source.

## Papers and article knowledge

Notero remains the authoritative bibliographic source. SimpRead remains the original
clipping library; its Name, URL, Origin, Tags, Note, Summary, Created and Last edited
time belong to the clipping/user workflow.

Papers retains these fields for source briefs and accepted reading results:

| Attributes | Purpose |
| --- | --- |
| Title, Original Title, Authors | Identify reading material |
| Date, Year, Publication | Publication context |
| Abstract | Original supplied abstract |
| Reading Summary | Generated reading summary, honest about evidence scope |
| Tags | Broad research direction, retaining useful source classifications |
| Keywords | Specific research problems, methods and mechanisms |
| Link, Code | Original reading link; explicitly supplied implementation |
| Related Papers | Evidence-supported relationships, not automatic tag similarity |
| Source Type, Source Page, Zotero URI, DOI | Provenance and duplicate matching |
| Brief Status, Publication Key, Last edited time | Publication bookkeeping |

Reading properties fill empty fields and preserve human values. Paper publication
updates only the assistant-owned body section. Administrative tags such as
`notion` and `ai-processed` are excluded. Unknown dates, venues, abstracts and code
links stay empty. Attachment links and abstracts never imply verified full-text reading.

Detailed citations, attachment paths and reference management remain in Notero.
Papers does not duplicate reading Status or reading progress. Legacy empty bibliography
columns were removed from the live Papers library in the earlier cleanup.

The current system assumes published output databases are not independently deleted
or moved. It does not automatically reconcile missing output pages.

## Research newspaper: four columns, one Collector

A single recommendation job runs two kinds of searches with the same Codex
Collector. **Exploration** uses interests, recent publication coverage by
breadth and age, and the Discovery Pool to find useful explanations, recent
research, deep reads and noteworthy events. **Tracking** searches separately
for each watched Idea using de-identified research excerpts, an optional public
topic and that Idea's search history. Each search has
its own budget. The two Feeds have separate selection and writing decisions.

By default, **Deep** (high effort, 20 queries) develops reusable search plans.
**Light** (medium effort, 6 queries) looks for changes, using saved plans when
available. Each Codex Collector session gets **10 minutes** by default
(`codex.collector_timeout_seconds: 600`). Exploration, each watched Idea and
any refill get separate sessions. For each Idea, those 10 minutes cover both
interpreting the research record and searching. Reading and writing have
separate deadlines. Web and MCP share the query budget. The host enforces the
MCP limit and checks reported and observable Web usage after the session.

The local Pool Editor prepares Chinese browsing text and matches candidates to
the tag catalog. Recommender ranks candidates and assesses their evidence.
Evidence Reader resolves promising titles to primary sources and prepares
reading notes for both assessment and writing. Older or abstract-only records
may need further reading before drafting. The edition first aims
for one verified publication per column and about **10 articles** overall. If a column
is missing or the Pool runs out while the edition is short, Collector can search once
more. The default budget covers 15 candidate reads. Strong articles from the last
round can bring the total to 12. Fewer articles, including none, are fine when
evidence or writing falls short. Writer turns selected evidence into a tutorial,
research brief, deep read or event note. Research Feed records the published articles.

Optional likes personalize the newspaper. Explicit Follow Up requests enter the proposal
and Workbench path.

```bash
# Start serve first, then submit from another terminal.
uv run python -m assistant run recommend-papers-deep --detach
uv run python -m assistant run recommend-papers-light --detach
uv run python -m assistant status WORKFLOW_ID --result
```

Sunday 06:30 deep and Monday-Saturday 07:00 light schedules gather candidates for one
shared daily edition. Successful initial collections are reused within their ISO week
or day for unchanged inputs. In execution history, open **收集研究候选** and
**追踪 Idea 的研究进展** for the mode, reported queries, sources, candidates
and failures. For each Idea, **确定主线追踪范围** shows the optional public topic
and search history. A reused batch appears under **检查可复用的追踪结果**.
Open the edition report to inspect
what each column searched for, its candidates, follow-up searches and actual publications.
Open **发布每日推荐** for a single article or **汇总每日推荐四栏工作** for the day.
Each entry lists the body figures, the cover choice and reason, drawing calls
and failures, and whether the page cover was verified, preserved or missing.
An article with no usable cover can still be published. If Notion cannot confirm
a cover write, the recovery report links to the published article. Resume the
failed workflow to retry on the same page.
Discovery Pool supports a quick skim in Chinese. Research Feed articles, summaries,
captions and recommendation reasons default to Simplified Chinese. Original source
titles and technical terms are preserved. New Research Feed entries use the existing
**Agent Summary** and **Agent Rationale** fields for a quick read. The summary
indicates what was reviewed. **Evidence Level** uses matching Notion options.

The control panel overview shows what needs your attention first, from resolving
changes or supplying information to checking results, approving work and choosing
what to retain. The most recently updated items lead each group. Check the latest
edition and watched Ideas for coverage gaps, even when the workflow completed.
Technical failures from the last seven days appear separately.
See the [column criteria and sources](docs/research-collection.md).

### Follow an Idea for focused research articles

If your Notion Ideas are missing **Daily Paper Watch**, configure
`notion.ideas_data_source_id`, stop the service, run
`uv run python -m assistant setup`, then start the service again. Setup also adds
the optional **Public Paper Topic** property.

Set `notion.focused_research_feed_data_source_id` to the dedicated **Focused
Research Feed** data source. Give the Notion integration access to it and to
**Ideas**. Keep **Title** (title), **Recommendation Date** (date), **Canonical
URL** (URL), **Idea** (one-way relation to Ideas), **Why Read** (text) and
**Stable ID** (text). Add **Article Ready** (checkbox) to that source in Notion.
Keep **Stable ID** hidden in reading views and leave both sync properties to the
assistant. Older leads remain available in the database without being converted
into new articles.

On the Dashboard, keep **今日精选** linked to the **Research Feed** Gallery.
Under **研究简报**, add one top-level heading 3 named **你可能关心**. Immediately
below it, link **Focused Research Feed** using Notion's **Feed** layout, or a Gallery
with page cover previews. Filter **Article Ready** to checked, show **Idea**
and **Why Read**, and sort **Recommendation Date** newest first.

For an optional summary of the Shanghai edition date, selection counts and
gaps, place a dedicated 🔎 callout directly between this heading and the view.
Set `notion.focused_dashboard_page_id` to the Dashboard page ID and grant read
and update access for the callout. When an inline database immediately follows
the heading, the assistant skips the summary and continues Feed publication.
Ambiguous or misplaced summaries produce a layout warning.

1. On an active Idea such as one marked **Developing** or **Testing**, check
   **Daily Paper Watch**. Keep observations, methods, open problems and next
   directions in your usual Idea notes or text properties. To prioritize a
   public topic, optionally enter a short phrase such as `multi-agent credit assignment`
   in **Public Paper Topic**. Uncheck **Daily Paper Watch** to stop future searches.
2. After the next deep or light run, open **研究简报 → 你可能关心** in Notion.
   To run it now, submit `uv run python -m assistant run recommend-papers --detach`.
   Open an article to see how an original result bears on your Idea, the
   experimental conditions, a comparison to try, and links to the paper and Idea.
   The console's **运行概览 → 你可能关心** shows the locally saved edition and offers
   **复制论文链接** for your usual Notion or Zotero capture workflow.

Each Shanghai-calendar day, the assistant follows up to two eligible Ideas, most
recently edited first. It aims for **about five articles in total** across those
Ideas. Set `runtime.recommendations.focused_target_count` (1–7) to adjust this
independently of Research Feed. The reader alternates between Ideas in rounds
of two candidates. A single Idea can use both turns. Once the edition reaches
its target, the assistant finishes that round and stops. At the default setting,
a sixth article can qualify in the same round as the fifth. Weak evidence can
leave the edition short or empty. The safety limit across all settings is eight.

Recognized prior leads and indexed Research Feed publications are skipped.
A completed edition with papers is reused for that day. If the edition is empty
or failed, submit another run after changing a watch
or when planning or retrieval recovers. The edition date and message distinguish
earlier results, no watches, no matches, and incomplete recommendations. Each selected
paper has one row in the archive, with its original Shanghai edition date. The
archive preserves edits to existing rows and retries pending editions on the
next recommendation run. Archive failures appear in the service log. A failed
Dashboard update can be retried by another run on the same day.

When a watch needs a fresh search, the Codex Collector receives de-identified
excerpts of the research record, its public search history and known papers.
An optional **Public Paper Topic** provides a starting point. If the Idea
has a **Project** or **Projects** relation to the configured Projects source,
up to two linked active or planning research cards contribute their **研究进展**
and **下一步** fields. No relation is required. In the same session, Codex
chooses which research questions to pursue and formulates public queries for
Web, arXiv and optional AMiner rec5. The local reader can also consider
relevant Pool papers. Verified bibliographic records can return to that Pool.

Each Idea has its own deep plan, recent queries and known papers. An unchanged
watch reuses a successful batch by ISO week for Deep or day for Light. Running
another mode or editing the watch can refresh that history even after articles
have been saved for today. Per Idea, the reader can inspect up to
`2 × (focused_target_count + 1)` candidates across all sources (12 by default). The reader checks the paper
identity and locates a passage in the original paper or the authors' dedicated
material. A publication list,
third-party summary or abstract alone cannot qualify. The Recommender checks
the passage against the watched Idea. Writer receives the public connection
and original-source reading notes. It has no general web search for this task.
When enabled, the Codex figure tool can inspect only the supplied arXiv paper.
Publication adds the private Idea link.

If evidence or writing falls short, the workflow tries further candidates
within these limits. Open the Idea workflow's writing and edition steps in the
console to inspect source gaps, omissions and artwork warnings. Completed
articles and their artwork are stored locally for retry. Each eligible draft
can incur separate writing and illustration calls. The broad Research Feed
run continues independently.

See [collection policy, public sources and costs](docs/research-collection.md),
the [newspaper sequence diagram](docs/newspaper-sequence.md), and editable
[information-flow.drawio](information-flow.drawio). Collector cadence does not cap the
separate configured model costs of ranking, assessment or primary-source evidence reading.

## Schedules, inspection and recovery

Start `uv run python -m assistant serve`, then open **http://127.0.0.1:8765/**
for the maintenance console: schedule daily jobs online, submit a single run,
browse saved results/steps, resume/cancel work, and preview execution-record cleanup.
Agent-call history links recorded provider traces to their originating business steps. See the
[console guide](docs/maintenance-console.md). See [local service](docs/local-service.md)
for remote access and maintenance scope.

This is an example of a custom local plan. Setting `runtime.schedules` selects
exactly the listed jobs. Omit it to inherit the complete shared plan on a
configured installation.

```yaml
runtime:
  directory: data/assistant
  batch_size: 20
  schedules:
    propose-tasks: "0 0 7 * * *"
    organize-articles: "0 15 7 * * *"
    process-signals: "0 30 7 * * *"
    process-workbench: "0 */15 * * * *"
    recommend-papers-deep: "0 0 7 * * 0"
    recommend-papers-light: "0 0 7 * * 1-6"
```

```bash
uv run python -m assistant serve
uv run python -m assistant status
uv run python -m assistant resume WORKFLOW_ID
```

Cron has six fields (seconds through weekday), using Asia/Shanghai by default.
Online plans can specify another time zone and persist their enabled state. Serve
removes Assistant-owned schedules removed from configuration; accepted runs remain.
Only serve launches DBOS and recovers compatible unfinished work. Manual jobs and
scheduled dispatch use the same serial business queue; schedule callbacks have a
separate trigger queue. run/status/resume are HTTP clients and work while serve is
running. Setup remains exclusive and requires stopping serve first.

See [Local service operation](docs/local-service.md) and the
[service sequence diagrams](docs/service-sequences.md). The business information-flow
Drawio remains a separate view of source/component/output responsibilities.

Collection identities use the ISO week or day. Daily edition identities include the
day and editorial policy/topic selection, and are shared across deep/light triggers.
Use resume for failed work after correcting its cause.

## Logs and testing

The shared logger prints workflow, step and component roles with readable item titles.
Business actions log their start and completion. Severity determines the record count;
`-v` adds diagnostic IDs, query fields and full tracebacks without changing that count.

```bash
uv run python -m assistant run process-workbench -v
```

Logger thresholds are configured in `src/logger/base_config.py`. Runtime traces and
recommendation reports live in the v2 runtime directory. Provider-reported token usage
is logged; cached input tokens are a subset of input tokens.

Optional file logging is disabled by default. `BaseConfig.file_log_dir` defaults to
`data/assistant/logs`; callers can override it when using another runtime location.
Existing logs are preserved when changing this default.

Internal development and verification materials live outside the project in
`~/.local/share/agentic-assistant-dev/work/`; dated historical archives and their
recovery manifests live in the sibling `~/.local/share/agentic-assistant-dev/archive/`
directory. See [AGENTS.md](AGENTS.md) for
the working agreement. User acceptance follows the commands and observable Notion
transitions above.

## Code map

The directory tree follows role ownership. Coordination returns interpretations and
judgments, execution completes delegated work, recommendations prepares the independent
newspaper, and data interfaces own source access and verified writes. Existing workflows
still own ordering, approvals and DBOS checkpoints.

```text
src/assistant/
  config.defaults.yaml         shared settings and recurring plan
  config.yaml                  private workspace credentials, IDs and overrides
  commands/                    serve/setup owners; run/status/resume HTTP clients
  workflows/tasks/             named business jobs matching run JOB
  workflows/steps/             shared intake and proposal checkpoints
  components/
    coordination/
      organizer/               interpret source material
      proposer/                draft reviewable proposals
      router/                  select pre-approval actions
      reconciler/              transform feedback into source revisions
      curator/                 select reusable accepted outcomes
    execution/
      planner/                 concrete plans and limits for review
      investigator/            public-source investigation
      task_worker/             approved execution and typed task results
      illustrator/             static and interactive figures with browser checks
      writer/                  reader-facing manuscripts and destination standards
    recommendations/
      collector/               acquisition briefs, saved directions and breadth-by-age policy
      discovery/               source candidates, quality provenance and identity
      evidence_reader/         accessible primary material and reading scope
      pool_editor/             Chinese browsing text and catalog matching
      recommender/             rankings, assessments and edition reports
    data/
      sources/                 source snapshots, extraction and feedback queues
      workbench/               proposals, human decisions and results
      discovery_pool/          broad cached discoveries and optional feedback
      research_feed/           selected editions and reading preferences
      publisher/               verified destination writes and publication receipts
  runtime/
    services.py                lazy role-to-provider wiring
    serialization.py           read historical model paths at the DBOS boundary
    service/
      server.py                loopback API and state/result/step queries
      client.py                CLI submission and result polling
      submissions.py           shared durable dispatch and recovery requests
      models.py                request contract and runtime identity
      presentation.py          saved business report formatting
    application.py             compose durable workflow instances
    recovery.py                existing recovery/version rules
    index.py                   local business mappings and editorial counts
src/plugins/
  coordination/                matching role, then provider (local, codex, ...)
  execution/                   matching capability, then provider
    direction_proposer/        TaskWorker specialization using its shared contract
    tools/                     arithmetic, original figure lookup and Illustrator delegation
  recommendations/             collector, public source tools, pool_editor, evidence_reader and recommender providers
    _shared/                   editorial policy shared within the newspaper
  data/                        sources, workbench, pool, Feed and publication providers
    publisher/notion/          accepted artifact and reading-brief writers
  _shared/                     provider SDK/configuration and transport helpers
src/logger/                    shared readable logging
```

A component's `models.py` owns its exchanged data and `protocol.py` defines its callable
contract. Other roles import that contract rather than defining a second version. Package
docstrings identify the input origin, output destination and responsibility.

Plugin paths mirror these role groups. For example, `coordination.router` with provider
`local` resolves to `plugins.coordination.router.local`. Existing YAML provider selections,
model options, action IDs and command names retain their meanings. Older
`local.worker_toolsets` selections (`calculator.local` or an empty mapping) still
apply when `tools.worker` is omitted.

Historical DBOS snapshots retain their original bytes. The serialization boundary maps
old component model paths to current owners and writes new snapshots using current paths,
with the same `py_pickle` format. Existing unfinished-work version checks still apply;
the reorganization neither migrates database rows nor clears workflow state.

### AMiner Daily Paper and Deep Research

Set `aminer.api_key` in your local `config.yaml` and restart `assistant serve`.
The default Codex Collector can choose `recommend_aminer` in either mode.
The key enables rec5 recommendations. Check the collection step for actual
source usage and failures. Collection never commissions a hosted report.

With this credential the proposal router can also select **学术文献调研 · AMiner 沉思**.
Review the proposed route in Workbench, approve it and run `process-workbench`
to receive the hosted research report. The general public-source investigation
action continues to use its configured provider.

## Local agent memory

Write ordinary feedback in Workbench. Submit proposal comments in **Human Instruction**
with the approval, revision or rejection decision. Submit result comments in **Result
Feedback** with the acceptance decision. The next Workbench processing or relevant
feedback reconciliation queues a separate memory review. A decision without written
feedback needs no model call. Existing finished work is not replayed.

The reviewer uses the manually maintained project instructions
[`revise-role-memory`](src/assistant/instructions/revise-role-memory.md), the
current task and comment, up to twelve earlier observations from other pages and
both complete notebooks. It can leave both unchanged, revise one or both, or
withdraw a preference. The background review uses the local proposer model by
default. Its execution record explains the decision and links to the Workbench
page. A failed model review can be retried independently of the original task.

Personal experience lives in `<runtime.directory>/v2/memory/organizer.md` and
`proposer.md`. Each decision reads its role's complete note plus the shared,
manually maintained [project instructions](src/assistant/instructions/project-agent.md).
DBOS checkpoints those instructions before the call, including for BrainStorm
proposal assessment. A new decision picks up revisions automatically. Each newly
written note is limited to 4,000 characters during revision; recall preserves its
entire text. Empty notebooks are valid. You can inspect the notes without editing
them. Existing active per-entry memories are consolidated into a role notebook on first use.

### Writing guidance for reader-facing outputs

Find and edit each research task in the [instruction directory](src/assistant/instructions/README.md). Local and Codex implementations share the same task requirements.

Edit the [project writing instructions](src/assistant/instructions/researcher-style-writing.md)
to change how agents explain findings in Chinese and English. Writer, Investigator,
BrainStorm, Curator and Research Feed assessment receive the full guide. Pool
translations, proposal drafts, execution plans and worker deliverables receive
its opening section plus an instruction about the reader's task. Each component
continues to own the output language, evidence requirements and structured fields.
Restart the service after editing the guide so all agent instances load the revision.

### Writer source checks

Writer can check a fact that matters to a manuscript, such as the syntax of a
command in the official manual. Investigator handles questions that require
collecting and comparing new evidence. A source check leaves the original reading
depth and the approved scope of the assignment intact.

| Assignment | Public web access while writing |
| --- | --- |
| New Paper or Knowledge entry, approved material organization, Research Feed article | Available for targeted checks |
| Report from an approved public-source investigation | Available for checks within that investigation |
| Proposal, direct answer, AMiner report, external result or archival of an accepted result | Supplied material only |
| Idea, Spark or research interest | Supplied material only |

The local Writer uses PydanticAI's native web search and the Codex Writer uses
the CLI's web search. Both providers default to allowing checks on eligible
assignments. To remove the tool entirely, set `writer_web_search: false` in
the selected provider's `local` or `codex` section and restart the service.
A request to use only supplied materials also guides the Writer's judgment.
The provider switch enforces the restriction independently of the prompt.

For an approved writing task, run `uv run python -m assistant run process-workbench`.
In **Agent 调用**, open the Writer call to inspect the publication decision,
missing evidence and search activity reported by the provider. An enabled tool
can go unused when the supplied evidence suffices. A completed model call can
still produce a draft that needs more evidence.

If a required check fails during material organization, the Workbench batch stops
and the item keeps its approval with an execution error. An optional test, such
as compiling an example when a compiler is available, can be reported as unrun.
Writer's web access supports reading public sources. It grants no local execution
capability.

## Component input boundaries

Source processors read original material and the current task. Reconciler uses a
model to integrate human feedback with the previous work, then returns a replacement
task; workflows retain full execution history and perform the source update.
Organizer, Proposer, Router and executors receive explicit business projections:
current purpose, human requirements, reference material and reusable results.
Proposal versions and accepted-plan authorization are attached by workflows.
Writer receives its assignment, evidence and current destination text. Publisher
receives manuscript/provenance and destination tokens after workflow authorization;
it does not receive the complete Workbench review record.

Run setup with the service stopped after loading this change to add Agent Task and
Agent Feedback Key. Existing pages are not rewritten during startup. Existing
history remains inspectable and is compacted when the next feedback round is
processed. Old DBOS snapshots keep their original fields and version checks.
The local reconciler_model defaults to proposer_model; reconciler_timeout_seconds
bounds each composition.
