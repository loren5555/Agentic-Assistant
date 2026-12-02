"""Read local invocation rows while DBOS remains the source of run identity."""

import json
import sqlite3

from assistant.runtime.invocations import FILENAME

ACTIVE = {"PENDING", "ENQUEUED", "DELAYED"}


def attach_invocations(db, metadata):
    path = metadata.directory / FILENAME
    if not path.is_file():
        return False
    try:
        db.execute("ATTACH DATABASE ? AS model_history", (path.as_uri() + "?mode=ro",))
        return bool(db.execute("SELECT 1 FROM model_history.sqlite_master WHERE name='invocations'").fetchone())
    except sqlite3.OperationalError:
        return False


SUMMARY_FIELDS = (
    "id", "workflow", "number", "step", "component", "harness", "provider", "model",
    "time", "ended_at", "status", "attempt", "tools", "tokens_in", "tokens_out", "cached",
)


def recorded_summary(row, module):
    summary = {field: row[field] for field in SUMMARY_FIELDS}
    summary["tools"] = json.loads(summary["tools"])
    summary["duration_ms"] = max(0, row["ended_at"] - row["time"]) if row["ended_at"] is not None else None
    if summary["status"] == "running" and row["workflow_status"] not in ACTIVE:
        summary["status"] = "unknown"
    return {**summary, "module": module, "source": "recorded"}
