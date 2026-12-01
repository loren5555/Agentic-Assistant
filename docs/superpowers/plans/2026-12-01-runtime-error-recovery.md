# Runtime Error Recovery Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Fix the publication failure seen in today's 03:00 and 04:00 jobs, validate the fix, and safely assess/retry the 07:00 recommendation failure.

**Architecture:** Keep the existing publisher flow unchanged except for removing the function-local shadowing import of `PageVersion`. Validate the deterministic Python failure with a focused import/compile check and inspect DBOS state read-only before any retry. Treat the model connection error as an operational issue and retry only after confirming the service/proxy path.

**Tech Stack:** Python, Pydantic, DBOS, SQLite, systemd, local proxy.

---

### Task 1: Remove the `PageVersion` local-scope bug

**Files:**
- Modify: `src/plugins/data/publisher/notion/briefs.py:220-222`

- [ ] **Step 1: Remove the conditional local import**

Delete the function-local import and use the module-level `PageVersion` import already present in the file.

- [ ] **Step 2: Compile the affected module**

Run: `python3 -m py_compile src/plugins/data/publisher/notion/briefs.py`

Expected: exit code 0.

### Task 2: Verify the runtime state

**Files:**
- Read-only: `data/assistant/v2/dbos.sqlite`
- Read-only: `deploy/systemd/agentic-assistant.service`

- [ ] **Step 1: Inspect the service unit and current process state**

Check the configured executable, environment file, restart policy, and active process without printing credentials.

- [ ] **Step 2: Confirm today's error roots**

Query today's DBOS records read-only and confirm the publication error is gone from source code while the historical records remain unchanged.

### Task 3: Retry only the affected work

**Files:**
- Read-only first: `src/assistant/cli.py`, `src/assistant/runtime/service/submissions.py`

- [ ] **Step 1: Identify the supported retry command**

Use the repository CLI/help and service submission path; do not manually mutate DBOS tables.

- [ ] **Step 2: Retry the two publication inputs after the service is running the fix**

Use the existing workflow recovery/retry mechanism and verify the resulting workflow status.

- [ ] **Step 3: Retry the 07:00 recommendation only if the model connection is available**

Otherwise report it as an unresolved external/provider connectivity issue rather than repeatedly submitting the same failing job.

### Task 4: Final verification

- [ ] **Step 1: Re-query DBOS for new failures**

Separate root operation errors from propagated `DBOS.getResult` rows.

- [ ] **Step 2: Report changed files, workflow IDs, and any remaining blocker**

Do not claim success for a job whose provider call or publication has not been verified.
