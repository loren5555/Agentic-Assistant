# Research newspaper sequence

```mermaid
sequenceDiagram
    autonumber
    participant Schedule as DBOS Schedules
    participant Dispatch as Recommendation Dispatch
    participant Daily as Daily Newspaper Workflow
    participant State as Local Checkpoints and Coverage
    participant Collector
    participant Codex as Codex Web Research
    participant Sources as arXiv, optional AMiner and Public Web
    participant Display as Pool Editor (local)
    participant Pool as Discovery Pool
    participant Editor as Recommender
    participant Reader as Evidence Reader
    participant Writer
    participant Figures as Figure Reader
    participant Illustrator
    participant Feed as Research Feed
    participant Focus as Focused Papers Workflow
    participant Ideas as Watched Ideas and Linked Projects
    participant Dashboard as Notion Dashboard
    participant Archive as Focused Research Feed
    participant Console as Console Overview

    alt Sunday schedule
        Schedule->>Dispatch: recommend-papers-deep
    else Monday through Saturday schedule
        Schedule->>Dispatch: recommend-papers-light
    else Manual request
        Dispatch->>Dispatch: Resolve auto, explicit deep, or explicit light
    end
    Dispatch->>Daily: Produce broad edition
    Daily->>State: Resolve collection identity by ISO week or day
    alt Successful collection checkpoint exists
        State-->>Daily: Reuse attributed discoveries
    else Acquisition needed
        Daily->>Pool: Read available candidate stock
        Daily->>State: Read interests, saved directions and 90-day coverage
        Daily->>Collector: Exploration with interests, breadth by age and Pool stock
        Collector->>Codex: Deep (high, 20 queries) or Light (medium, 6 queries)
        Note over Collector,Codex: 600 seconds per session, Web and MCP share the query budget
        loop Searches chosen for the four columns
            Codex->>Sources: Web, arXiv or optional AMiner rec5
            Sources-->>Codex: Public evidence or source failure
        end
        Codex-->>Collector: Candidates, queries, channels, limitations and directions
        Collector->>State: Preserve deep plan and update recent searches
        opt API discoveries need Chinese display text
            Collector->>Display: Prepare Chinese browsing text and match catalog directions
            Display-->>Collector: Chinese display text and tags with original identity retained
        end
        Collector-->>Daily: Attributed discoveries
    end

    Note over Daily,Pool: On source failure, existing Pool stock remains eligible
    Daily->>Pool: Merge each distinct acquired batch once, preserving feedback
    Daily->>State: Resolve shared daily edition identity
    alt Edition already complete
        State-->>Daily: Return saved report without new publication
    else New edition
        Daily->>Pool: Read current eligible entries
        Pool-->>Editor: Available candidates
        Editor->>State: Read soft breadth-by-age coverage targets
        Editor->>Reader: Rank candidates and request evidence for assessment and writing
        Reader->>Sources: Resolve promising titles and read primary material
        Sources-->>Reader: Primary material and access limits
        Reader-->>Editor: Excerpts, locations, writing notes, provenance and limits
        Editor->>Editor: Assess evidence and reading value within each column
        Note over Editor,State: Aim for about ten articles with a shared budget of fifteen candidate reads
        opt Missing columns or Pool exhausted below target
            Editor->>Collector: Request one extra Light session, prioritizing missing columns
            Collector-->>Editor: New candidates and source results
        end
        opt Initial evidence is insufficient for writing
            Editor->>Reader: Request further reading
            Reader-->>Editor: Extended evidence or retained original with limitations
        end
        Editor->>Writer: Supply verified materials and column purpose
        opt A source figure helps the reader compare results
            Writer->>Figures: Inspect the original paper
            Figures-->>Writer: Verified images, captions and source references
        end
        opt Exploring a mechanism helps the reader
            Writer->>Illustrator: Commission or revise a static or interactive figure with optional attachments
            Illustrator-->>Writer: PNG preview, browser observations and figure reference
        end
        Writer-->>Editor: Drafts, verified body figures, cover choice and drawing outcomes
        Editor->>Feed: Prioritize one per column, allow qualified extras from the last round up to twelve total
        Feed->>Feed: Place images and embeds, preserve existing covers
        opt Empty cover and a verified PNG is available
            Feed->>Feed: Apply the selected cover and verify by readback
        end
        Feed-->>Editor: Article link and verified, preserved or missing cover
        Feed-->>State: Record confirmed publication and age-at-recommendation
        Editor->>Pool: Mark confirmed selections
        Editor->>State: Save coverage, evidence, articles, figure sources, cover outcomes and gaps
    end
    Daily-->>Dispatch: Broad edition result or error
    opt Live recommendation providers
        Dispatch->>Focus: Track watched Ideas in the same mode as Exploration
        Focus->>State: Check date and any saved articles
        opt Current Shanghai date
            Focus->>Ideas: Read up to two active watches and linked research cards
            loop Each Idea independently
                Focus->>State: Check batch for watch, mode and period
                alt Reusable batch
                    State-->>Focus: Public candidates and limitations
                else Fresh acquisition
                    Focus->>Collector: De-identified research excerpts and optional public topic
                    State-->>Collector: Per-Idea plan, recent queries and known papers
                    Collector->>Codex: Interpret this Idea, choose public queries and search in one session
                    Note over Collector,Codex: 600 seconds total per Idea, Light 6 or Deep 20 queries
                    Codex->>Sources: Web, arXiv or optional AMiner rec5
                    Sources-->>Codex: Public evidence or source failure
                    Codex-->>Collector: Candidates, queries, channels, limitations and directions
                    Collector->>State: Update this Idea's history and preserve deep plan
                    Collector-->>Focus: Public candidates and limitations
                end
            end
            opt No articles saved for today
                Pool-->>Focus: Matching public papers and prior exclusions
                Focus->>Editor: Rank per Idea
                loop Alternate Ideas within reading budgets
                    Focus->>Reader: Locate paper or authors' account from public metadata
                    Reader-->>Focus: Original excerpt, location, writing notes, verified identity
                    Focus->>Editor: Match primary passage to private Idea record
                    opt Both excerpts verified and connection safe to share
                        Focus->>Writer: Public connection and paper evidence only
                        Writer-->>Focus: Chinese article with Feed visuals or evidence gap
                        Focus->>State: Save ready article and artwork independently
                    end
                    Note over Focus,State: Check shared target after each pair of reads (about five articles)
                end
                Focus->>Pool: Verified new public bibliography only
                Focus->>State: Save article references or the empty/source state
            end
        end
        opt Dashboard page configured for today's edition
            Dispatch->>State: Read the saved focused edition for today
            Dispatch->>Dashboard: Check layout and update the dedicated callout if present
            Note over Dispatch,Dashboard: The inline Focused Research Feed alone needs no summary write
            Note over Dispatch,Dashboard: Another run can retry a failed sync
        end
        opt Focused Research Feed configured
            Dispatch->>State: Read saved editions that still need archiving
            Dispatch->>Archive: Publish articles by Stable ID and verify Article Ready
            Dispatch->>State: Record editions confirmed in the archive
            Note over Dispatch,Archive: A failed edition stays pending for the next run
        end
    end
    Dispatch-->>Schedule: Return broad edition outcome
    Console->>State: Read latest focused edition and label older dates
```

[Editable Mermaid source](newspaper-sequence.mmd)
