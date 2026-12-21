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
    participant Local as Scholarly Source Tools
    participant Sources as arXiv, optional AMiner and Public Web
    participant Pool as Discovery Pool
    participant Editor as Recommender
    participant Writer
    participant Figures as Figure Reader
    participant Illustrator
    participant Feed as Research Feed
    participant Focus as Focused Papers Workflow
    participant Ideas as Notion Ideas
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
        Daily->>Collector: Supply the four column briefs
        alt Deep mode
            Collector->>Codex: Delegate adaptive acquisition
            loop Within time and source-tool budgets
                Codex->>Sources: Search web or call read-only arXiv tools
                Sources-->>Codex: Public metadata and attributable evidence
            end
            Codex-->>Collector: Candidates, limitations and reusable directions
            Collector->>State: Save weekly directions and result
        else Light mode
            Collector->>Local: Seek frontier and mainline work using gaps and stock
            loop Within query and pagination budgets
                Local->>Sources: Search arXiv; optional AMiner recommendations
                Sources-->>Local: Metadata or explicit source failure
            end
            Local-->>Collector: Candidates and retrieval limits
            opt Open-ended columns need discoveries
                Collector->>Codex: Find useful learning material and noteworthy public events
                Codex->>Sources: Search the public web
                Sources-->>Codex: Sources and findings
                Codex-->>Collector: Learning and event leads
            end
            Collector->>State: Save daily collection by column
        end
        opt API discoveries need Chinese display text
            Collector->>Editor: Prepare Pool titles and summaries
            Editor-->>Collector: Chinese display text with original identity retained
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
        Editor->>Sources: Resolve promising titles and read primary material
        Sources-->>Editor: Source excerpts, synopsis, provenance and access limits
        Note over Editor,Sources: Primary-source reading uses its configured provider
        Editor->>Editor: Assess evidence and reading value within each column
        opt A column needs qualified material
            Editor->>Collector: Request one targeted pass for missing columns
            Collector-->>Editor: New candidates and source results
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
        Editor->>Feed: Publish qualified articles, prioritizing one per column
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
        Dispatch->>Focus: Refresh the local focused edition
        Focus->>State: Check for papers already shown today
        opt No papers saved for today
            Focus->>Ideas: Read up to two opted-in active Ideas and their research notes
            Focus->>Editor: Derive up to three public search groups per Idea
            Note over Focus,Editor: An optional Public Paper Topic takes priority
            Focus->>Sources: Search with validated keyword groups via AMiner rec5
            opt AMiner unconfigured or no useful lead for the Idea
                Focus->>Sources: Try the same approved groups with arXiv
            end
            Focus->>Editor: Match primary evidence to the Idea's research record
            Focus->>State: Save at most three new leads or the empty/source state
        end
        opt Dashboard page configured for today's edition
            Dispatch->>State: Read the saved focused edition for today
            Dispatch->>Dashboard: Sync the dedicated callout in place
            Note over Dispatch,Dashboard: Another run can retry a failed sync
        end
        opt Focused Research Feed configured
            Dispatch->>State: Read saved editions that still need archiving
            Dispatch->>Archive: Create missing paper rows by Stable ID
            Dispatch->>State: Record editions confirmed in the archive
            Note over Dispatch,Archive: A failed edition stays pending for the next run
        end
    end
    Dispatch-->>Schedule: Return broad edition outcome
    Console->>State: Read latest focused edition and label older dates
```

[Editable Mermaid source](newspaper-sequence.mmd)
