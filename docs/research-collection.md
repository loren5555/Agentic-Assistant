# Coverage-driven research collection

The newspaper collects before editing. In Exploration, Collector searches for four kinds of material.
It reads interests, publication coverage, current Pool stock and reusable queries.
The local Pool Editor prepares Chinese titles and summaries and matches research
directions to the catalog. The Pool keeps one record per discovery and retains
why it may suit a column. Recommender ranks candidates and assesses their
evidence by column. Writer prepares
each article for the Research Feed and can check specific claims against public
primary sources while drafting. These checks leave the selection decision and
recorded reading depth intact. Explicit Workbench follow-up remains a separate task.

For both Exploration and Tracking, Evidence Reader identifies relevant results
and where they appear in the primary source. Assessment and writing share this
reading. When the original evidence is insufficient, for instance an older
checkpoint with only an abstract, the Exploration workflow can extend the
reading at **准备推荐文章的写作证据**. Writer chooses which figures help explain
the result. It can inspect
original arXiv figures through `read_figures` and commission an interactive
demonstration through `illustrate`. A demonstration illustrates a mechanism.
The original paper supplies the experimental evidence.

| Column | Reader's question | Where Collector looks |
| --- | --- | --- |
| Understanding Daily | What useful principle, theory or technique can I learn today? | Codex searches tutorials, original explanations, practical accounts and foundational papers. |
| Frontier Radar | What recent work changes what I know about a research direction? | arXiv and AMiner supply scholarly leads. The publication date is checked against the configured recent window. |
| Mainline Deep Read | Which source helps answer a question I am working on? | Query scholarly sources using public research topics and interests. Read the primary methods, derivations or results relevant to the question. |
| Exceptional Event | What noteworthy development should I know about? | Codex searches the public web for new models, releases, demonstrations and other developments. Original announcements or project material provide evidence. |

A promising title can lead to a DOI, author page or other primary source. The reading
evidence records identity, attributable dates and how much was accessible. Date evidence
helps place work in Frontier Radar. Substantive original sections can support a Mainline
Deep Read when they answer its question. An article describes its actual reading scope.

See the [business information-flow diagram](../information-flow.drawio),
[newspaper sequence](newspaper-sequence.md), and [local service sequence](service-sequences.md).

## Run on the dedicated local host

```bash
uv sync
uv run python -m assistant serve
```

Use another terminal with the same configuration:

```bash
uv run python -m assistant run recommend-papers-deep --detach
uv run python -m assistant run recommend-papers-light --detach
uv run python -m assistant status
uv run python -m assistant status WORKFLOW_ID --result
```

Normal `recommend-papers` chooses deep on the configured deep_weekday (Monday=0,
Sunday=6), otherwise light. Explicit deep/light commands select the mode directly.

The shared Shanghai-time schedule includes these two entries:

```yaml
runtime:
  schedules:
    recommend-papers-deep: "0 30 6 * * 0"
    recommend-papers-light: "0 0 7 * * 1-6"
```

They enqueue the same serial business dispatch, with different collection modes.
Sunday runs deep acquisition. Monday-Saturday use the lighter daily collection.
Both wait for acquisition before selecting the day's newspaper.

Serve remains foreground for IDE debugging. The optional systemd user service can
supervise it without changing workflow code; see [local operation](local-service.md).
The implementation does not install/start a host service automatically.

## Collector modes and costs

Both recommendation schedules request a mode for **Exploration** and
**Tracking**. The default Collector uses the logged-in Codex CLI. Each
Exploration search and each eligible watched Idea gets a separate session.
An optional Exploration refill always gets one Light session.

| Mode | Default effort | Query budget per session | What to look for |
| --- | --- | --- | --- |
| Deep | high | 20 | Map the research question and save directions for later searches. |
| Light | medium | 6 | Check changes against known work and recent queries. Start from current topics if there is no plan. |

Both modes can use live Web search, `search_arxiv` and `recommend_aminer` from
`tools.collector`. AMiner rec5 is available with a configured key. Only an
approved Workbench task may commission AMiner deep research. MCP enforces a
shared call limit across scholarly tools. All searches, including failed queries,
count toward the session budget in the instructions. The CLI runs native Web
searches itself. The host checks visible and reported counts after completion
and records overruns. It cannot interrupt a Web call at the query limit.

Each Codex Collector session gets 600 seconds by default, including tool use.
For Tracking, that single deadline covers understanding the Idea, deciding which
connections to investigate, formulating public queries and searching.
Exploration, two watched Ideas and a refill have four separate search budgets
totaling 40 minutes. Reading, writing and illustrations have
separate deadlines. Jobs share a serial
queue. A CLI disconnect leaves accepted jobs running. Use `--detach` and
inspect the execution history. Give the job enough time before Shanghai
midnight, as past-day watches are skipped.

### How to inspect a run

In **执行记录**, expand **收集研究候选** and **追踪 Idea 的研究进展**. Check the
mode, Idea title, reported public queries, channels, candidates and failures.
An empty search with a timeout indicates incomplete coverage. A source can
fail while another supplies candidates. **确定主线追踪范围** distinguishes the
optional public topic, saved directions and recent searches from queries
reported this time. **检查可复用的追踪结果** indicates
whether the previous watch batch was reused. The two edition summaries show
which candidates became articles. The CLI job result describes the broad edition.

### What gets reused

Exploration reads recommendation interests, current Pool stock and the
breadth-by-age table. Tracking reads up to two active Ideas with **Daily Paper
Watch**. An existing **Project** or **Projects** relation to the configured
Projects source can add context. For each watched Idea the assistant checks
the first two linked pages and uses up to 120 characters apiece from **研究进展**
and **下一步** on Research projects with Active or Planning status. No
project-wide scan or new field is required. If the lookup fails, the Idea
step reports incomplete notes and other available context remains usable.

For a fresh search, the Codex Collector receives de-identified excerpts of
the watch record, an optional public topic, public bibliographic metadata and
the Idea's search history. It interprets the observations and chooses public
technical terms in the same session that searches the sources. The instructions
keep private names, verbatim notes and unpublished results out of queries.
The host cannot inspect native Web queries before the CLI sends them.
Each Idea has an independent
plan, known works and recent searches. Its successful batch can be reused
for the same mode, period and unchanged watch record. Editing a watch or
running the other mode can refresh the plan while preserving today's saved
articles. Paper selection can draw on matching Pool entries. Verified new
bibliography can enter the shared Pool. Private Idea notes and the personal
assessment stay out of that exchange.

A successful deep Exploration batch is checkpointed by ISO week, and a light batch by day. Weekly
identity does not vary with a changed preference or prompt, so repeated submissions
cannot silently buy a second successful weekly scan. Failed invocations can consume
quota; an explicit retry of failed work may call Codex again. Change code/config only
with the normal version/recovery checks in mind.

Both modes share the daily edition identity for the same Research Feed settings.
Running light and deep on one day saves both batches to the Pool. The second run
reuses the completed edition, leaving new candidates for the next edition. Changing
the broad recommendation settings can open another edition on the same day, so
apply changes between publication days. Changing only the focused article target
leaves this identity intact. Collection failures are visible in the
report and do not prevent selecting from existing usable Pool stock.

Collector cost and reading cost are independent. Candidates use the configured evidence reader;
with `providers.evidence: codex`, daily editorial reading can still consume Codex quota.
Chinese Pool display preparation and local ranking/assessment also retain their
configured model usage. Original paper titles are preserved separately from display translations.

## Breadth-by-age coverage

The default breadth weights remain Core 40%, Broader 30%, Neighboring 20% and
Cross-disciplinary 10%. Publication ages are disjoint calendar intervals:

| Age | Weight |
| --- | --- |
| 0-7 days inclusive | 5% |
| More than 7 days, up to 1 calendar month | 15% |
| More than 1 month, up to 3 months | 20% |
| More than 3 months, up to 6 months | 15% |
| More than 6 months, up to 1 year | 15% |
| More than 1 year, up to 3 years | 15% |
| More than 3 years | 15% |

The target of a cell is the product of normalized breadth and age weights. Confirmed
publications from the last 90 days determine actual coverage. Age is recorded at the
recommendation date and never reclassified simply because time passes. Unknown/future
publication dates remain outside this table. Old existing editions lack these new age
snapshots, so the table warms up from newly confirmed publications rather than inventing
historical ages. Retrying publication does not count twice.

Collector priorities account for available stock and recent coverage. The broad
Research Feed aims for about ten articles per edition (`minimum_count`). It
prioritizes one verified article per enabled column and may publish fewer, even
zero. Reading starts with a shortlist sized to the target, subject to the shared
budget. A missing column gets priority for one additional light search. If all
columns have articles but the Pool runs out below target, that search can cover
any column with space left. Both searches use the configured per-pass limits.

The default `reading_budget` covers 15 candidates across all rounds. If needed,
each further round reads up to four candidates with all columns enabled. Once
coverage and target are met, reading stops. Already assessed articles from the
final round may bring the edition to 12 (`selected_count`). Each attempted
article can incur separate reading, writing and illustration costs. An existing
lower cap alone also lowers the inherited target. When setting both explicitly,
keep `minimum_count` at or below `selected_count`.

If a column has no publishable candidate, the execution report shows the coverage gap
and any retrieval failures. Frontier Radar has its own configurable 90-day window.
Older useful work can appear in the other columns when it serves their purpose.

Relevant settings:

```yaml
runtime:
  recommendations:
    minimum_count: 10
    selected_count: 12
    reading_budget: 15
    coverage_days: 90
    ages:
      week: 0.05
      month: 0.15
      quarter: 0.20
      half_year: 0.15
      year: 0.15
      three_years: 0.15
      older: 0.15
    collector:
      deep_provider: codex
      light_provider: codex
      deep_weekday: 6
      max_queries: 6
      deep_max_queries: 20
      max_candidates: 40
      context_pool_size: 30
      frontier_days: 90
codex:
  collector_light_effort: medium
  collector_deep_effort: high
  collector_timeout_seconds: 600
  discovery_timeout_seconds: 5400
tools:
  collector: [search_arxiv, recommend_aminer]
```

The Light and Deep provider settings apply to Exploration. To use the default
Light provider, remove any earlier `light_provider: local` override.
Tracking uses the Codex Collector in both modes.
Set `codex.collector_timeout_seconds` to change the search deadline for both
modes. The separate `codex.discovery_timeout_seconds` applies to legacy
Discovery and replay of historical topic extraction.

Exploration directions and recent queries live in
`runtime.directory/v2/collector-directions.json`. Per-Idea plans and batches
live in the local index. Keep the local DBOS store private. Its checkpoints
include watched Idea records. Tracking reports omit the research excerpts.
Daily reports keep
candidate evidence, raw public review notes, reviewer/author attribution and limitations.

## Public sources and access limits

OpenReview is excluded from current collection and reading. No OpenReview account or
source configuration is required. Cached entries can be read using a verified independent
DOI or primary-source link; entries with only OpenReview links are skipped. Historical
source identity and stored discussion metadata remain intact.

The configured evidence reader opens independent primary sources
and reports the materials it accessed, along with source failures and gaps.

### Recommendation Tags

Run `uv run python -m assistant setup` with the service stopped. Setup creates
Recommendation Tags under Assistant and adds a
relation of that name to Discovery Pool, Research Feed and Papers. Existing
Topics, Keywords and legacy multi-select Tags retain their values. Existing
records can be linked directly in Notion. New discoveries and paper briefs are
classified against the catalog during preparation. Accepted Feed papers carry
their source relations into Papers.

Each catalog row has a Name, Definition, Aliases, Priority, Feedback Weight and
Paused checkbox. Create a row in Notion and enter its Name. A blank Priority
on a manually created row counts as 1. Supply a Definition or Aliases to help
readers match papers to it. The next fresh preference read uses the row.
Setup accepts explicit --recommendation-topic values as an optional way to add
missing rows. Normal setup reads no local topic list. Newly discovered directions
start at 0. Set Priority to steer searches explicitly. Liking a linked publication
adds one point per direction, up to four, across the three collections using its
publication identity. Preference reads recompute Feedback Weight, including when
likes are removed. Paused directions remain available for classification. Directions with a positive combined weight
guide discovery and ranking within the existing
breadth-by-age coverage policy. Unlinked historical papers can still be read and
ranked from their metadata; link them to include their likes in tag weights.
