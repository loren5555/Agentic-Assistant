# Research assistant task instructions

Edit the Markdown for the help you want to change. These files are the maintained research
requirements used by the normal application entry points; provider Python code retains
output schemas, tools, permissions, budgets and execution handling. The same task file
is used when local and Codex providers implement the same responsibility.

| Help | Task file | Application responsibility |
| --- | --- | --- |
| Understand an input | [organize-input](organize-input.md) | Organizer |
| Propose outstanding work | [propose-task](propose-task.md) | Proposer |
| Explain a decision in Workbench | [write-proposal](write-proposal.md) | Writer |
| Review exploration candidates | [assess-exploration](assess-exploration.md) | Proposer Assessor |
| Select a capability | [route-task](route-task.md) | Router, local / Codex |
| Explore research connections | [explore-research](explore-research.md) | BrainStorm |
| Maintain ongoing projects | [maintain-projects](maintain-projects.md), [review-projects](review-projects.md) | Project Steward |
| Investigate a public question | [investigate-question](investigate-question.md) | Investigator, local / Codex |
| Commission literature research | [investigate-literature](investigate-literature.md) | AMiner Investigator |
| Prepare a reviewable plan | [plan-task](plan-task.md) | Planner, local / Codex |
| Complete approved work | [complete-task](complete-task.md) | TaskWorker |
| Answer from available material | [answer-question](answer-question.md) | DirectAnswer |
| Run an approved experiment | [run-experiment](run-experiment.md) | ExperimentWorker |
| Suggest research directions | [propose-direction](propose-direction.md) | DirectionProposer |
| Arrange durable contributions | [curate-results](curate-results.md) | Curator |
| Write a manuscript | [write-manuscript](write-manuscript.md) | Writer, local / Codex |
| Select source figures and review interactive demonstrations | [write-illustrations](write-illustrations.md), [review-illustrations](review-illustrations.md) | Writer, Codex MCP or local composition |
| Incorporate feedback | [reconcile-feedback](reconcile-feedback.md) | Reconciler |
| Continue after source changes | [resolve-change](resolve-change.md) | Resolver |
| Learn lasting preferences | [revise-role-memory](revise-role-memory.md) | MemoryReviewer |
| Explore interests and track watched Ideas in light or deep mode | [collect-research](collect-research.md) | Codex Collector |
| Discover public material | [discover-research](discover-research.md) | Discovery |
| Read primary material for assessment and writing | [read-evidence](read-evidence.md) | Evidence Reader |
| Evaluate reading value | [assess-recommendation](assess-recommendation.md) | Recommender |
| Replay historical topic extraction for a watched Idea | [extract-tracking-topics](extract-tracking-topics.md) | Collector, legacy local model |
| Replay historical focused search planning | [plan-focused-search](plan-focused-search.md) | Recommender |
| Match paper evidence to a watched Idea | [assess-focused-paper](assess-focused-paper.md) | Recommender |
| Explain the evidence for a watched Idea | [write-focused-feed](write-focused-feed.md) | Writer |
| Rank available candidates | [rank-candidates](rank-candidates.md) | Recommender Rank |
| Prepare Chinese browsing text | [translate-pool](translate-pool.md) | Pool Editor, local |
| Match research directions | [tag-directions](tag-directions.md) | Readers and Pool Editor |

[project-agent](project-agent.md) supplies the common research purpose to the main
research roles. [researcher-style-writing](researcher-style-writing.md) has an introductory
section for compact guidance and subsequent sections for full writing guidance. Writer
also loads [paper](write-paper.md), [knowledge](write-knowledge.md),
[report](write-report.md) or [feed](write-feed.md) requirements for the requested format.
The introduction belongs at the start of manuscript `content`; catalog `summary` serves
quick browsing separately.

For Workbench, [write-proposal](write-proposal.md) guides how Writer explains a
decision to a returning researcher. Proposer supplies the suggestion and Router
selects the capability for executable work. Writer describes the effect of the
current decision. The approved scope and execution parameters stay separate
from the text prepared for the reader.

Keep first-read explanations and searchable headings in the introductory section so
compact calls receive both. Full guidance adds worked examples, evidence boundaries
and reference aids. Feed articles default to Simplified Chinese unless explicitly
requested otherwise. Each Feed category has its own teaching goal. Paper notes use
the original title and follow the research question. Knowledge tutorials start with
a minimal example and expand into sections readers can find by task.

Recommendation helpers share [quality](recommendation-quality.md) and
[Chinese Pool language](pool-language.md) guidance. Collector uses scholarly search
tools alongside Codex for open-ended learning topics and public events. For each
watched Idea, the Codex Collector interprets de-identified excerpts, chooses
public search terms and searches in one session. Tag and field
policies and preference review use their own focused guidance. Organizer and Proposer
use their respective personal notebooks;
current explicit requirements take priority. Editing these files does not rewrite notebooks,
old outputs or saved DBOS results. Existing agents may retain loaded instructions until
normal service restart; completed durable steps continue to reuse checkpointed results.

The legacy Briefer and its DBOS step names remain available for historical replay. Current
source archival uses Curator → Writer → Publisher. Historical model classes and stored
research data are retained.

Feed publication requires accessible primary evidence, a qualified assessment and a ready
manuscript. Mainline Deep Read answers a concrete current question using substantive original
material, with the reading scope stated. Frontier Radar uses an attributable original date
within its recency window. Exceptional Event describes what the primary announcement or
demonstration supports. Understanding Daily explains a useful concept with a concrete example.

## Discussion numbers

| Number | Editable task or retained boundary |
| --- | --- |
| P01 | [organize-input](organize-input.md) |
| P02 | [propose-task](propose-task.md) |
| P03 | [assess-exploration](assess-exploration.md) |
| P04 | [route-task](route-task.md) |
| P05 | [explore-research](explore-research.md) |
| P06 | [investigate-question](investigate-question.md) |
| P07 | [investigate-literature](investigate-literature.md) |
| P08 | [plan-task](plan-task.md) |
| P09 | [complete-task](complete-task.md) |
| P10 | [answer-question](answer-question.md) |
| P11 | [run-experiment](run-experiment.md) |
| P12 | [propose-direction](propose-direction.md) |
| P13 | [curate-results](curate-results.md) |
| P14 | [write-manuscript](write-manuscript.md) |
| P15 | [reconcile-feedback](reconcile-feedback.md) |
| P16 | [resolve-change](resolve-change.md) |
| P17 | [revise-role-memory](revise-role-memory.md) |
| P18 | [collect-research](collect-research.md) |
| P19 | [discover-research](discover-research.md) |
| P20 | [read-evidence](read-evidence.md) |
| P21 | [assess-recommendation](assess-recommendation.md) |
| P22 | [rank-candidates](rank-candidates.md) |
| P23 | [translate-pool](translate-pool.md) |
| P24 | Historical Briefer; retain DBOS replay bindings, no new task body. |
| P25 | [project-agent](project-agent.md) |
| P26 | [researcher-style-writing](researcher-style-writing.md) |
| P27 | [write-paper](write-paper.md) |
| P28 | [write-knowledge](write-knowledge.md) |
| P29 | [write-report](write-report.md) |
| P30 | [write-feed](write-feed.md) |
| P31 | Existing personal notebooks retained in their established scope; no bulk rewrite. |
| P32 | [Quality](recommendation-quality.md) and [Pool language](pool-language.md) |
| P33 | [tag-directions](tag-directions.md) |
| P34 | [plan-focused-search](plan-focused-search.md) |
| P35 | [assess-focused-paper](assess-focused-paper.md) |
| P36 | [maintain-projects](maintain-projects.md) |
| P37 | [write-proposal](write-proposal.md) |
| P38 | [write-focused-feed](write-focused-feed.md) |
