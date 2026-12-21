"""Present saved DBOS runs to the browser without executing business work.

Input: panel filters and execution IDs. Output: paginated summaries and saved
inputs, results, checkpoints and relationships. Payloads are loaded only when a
run is opened; metadata queries stay in the read-only SQLite adapter.
"""

import asyncio
from dataclasses import asdict, is_dataclass
from datetime import date, datetime
from enum import Enum
from pathlib import Path
import re
import sqlite3
from zoneinfo import ZoneInfo

from dbos import DBOS, WorkflowStatus
from pydantic import BaseModel
from starlette.exceptions import HTTPException
from starlette.routing import Route

from assistant.runtime.invocations import redact_text, safe_payload
from logger import get_logger
from plugins._shared.notion.excerpts import report_data

from .activity import UsageTotals, activity, call_detail, calls_page
from .presentation import error_message
from .metadata import RunFilters
from .research_overview import research_overview

logger = get_logger("runtime.service.monitoring")


def chatgpt_status(settings) -> str | None:
    """Report only local session availability for configured ChatGPT models."""
    from plugins._shared.chatgpt import is_chatgpt_model, is_connected

    local = settings.provider_options.get("local", {})
    if not any(
        key.endswith("_model") and isinstance(value, str) and is_chatgpt_model(value)
        for key, value in local.items()
    ):
        return None
    return "connected" if is_connected() else "login_required"


def focused_overview(index):
    """Serve the latest saved edition even if today's scheduled run has yet to finish."""
    try:
        edition = index.focused_edition()
    except (OSError, sqlite3.Error, ValueError):
        logger.exception("Could not read the local focused paper edition.")
        return {"status": "unavailable", "failures": ["storage"]}
    if edition is None:
        return {"status": "idle"}
    today = datetime.now(ZoneInfo("Asia/Shanghai")).date().isoformat()
    return {**edition.model_dump(mode="json"), "stale": edition.day < today}


def document(value):
    """Prepare saved values for display without sending media or expiring links."""
    return report_data(_document(value))


def _document(value):
    """Convert saved typed values into inspectable JSON, never rendered HTML."""
    if isinstance(value, WorkflowStatus):
        return {field: _document(getattr(value, field, None)) for field in (
            "workflow_id", "name", "status", "created_at", "completed_at", "output", "error"
        )}
    if isinstance(value, BaseModel):
        return value.model_dump(mode="json")
    if is_dataclass(value) and not isinstance(value, type):
        return _document(asdict(value))
    if isinstance(value, dict):
        return {str(key): _document(item) for key, item in value.items()}
    if isinstance(value, (list, tuple)):
        return [_document(item) for item in value]
    if isinstance(value, (date, datetime, Path, Enum)):
        return str(value)
    if value is None or isinstance(value, (str, int, float, bool)):
        return value
    return str(value)


def routes(application, metadata, respond):
    """Bind observation endpoints to one already-running DBOS instance."""

    async def runs(request):
        filters = RunFilters.model_validate(dict(request.query_params))
        logger.debug(
            "Reading panel execution summaries: page=%d scope=%s.",
            filters.page,
            filters.scope,
        )
        result = await asyncio.to_thread(metadata.list_runs, filters)
        logger.debug(
            "Panel execution summaries read: returned=%d total=%d.",
            len(result["items"]),
            result["total"],
        )
        return respond(result)

    async def detail(request):
        workflow_id = request.path_params["workflow_id"]
        logger.debug(
            "Reading saved panel execution details.",
            extra={"details": {"workflow": workflow_id}},
        )
        summary = await asyncio.to_thread(metadata.get, workflow_id)
        if not summary:
            raise HTTPException(404, "Workflow not found")
        saved = await DBOS.get_workflow_status_async(workflow_id)
        if not saved:
            raise HTTPException(404, "Workflow no longer exists")
        steps = await DBOS.list_workflow_steps_async(workflow_id)
        references = await asyncio.to_thread(metadata.references, workflow_id)
        logger.debug(
            "Saved execution details read: title=%r steps=%d.",
            summary["title"],
            len(steps),
        )
        return respond(
            {
                "run": summary,
                "input": safe_payload(document(saved.input)),
                "output": safe_payload(document(saved.output)),
                "error": redact_text(error_message(saved.error, saved.status)) if saved.error else None,
                "steps": safe_payload(document(steps)),
                "references": references,
            }
        )

    async def report(request):
        data = await asyncio.to_thread(activity, metadata, request.path_params["workflow_id"])
        if data is None:
            raise HTTPException(404, "Workflow no longer exists")
        return respond(data)

    async def calls(request):
        cursor = request.query_params.get("before")
        before_time, before_id = 2**63 - 1, ""
        if cursor:
            match = re.fullmatch(r"([0-9]{1,19}):(i-[a-f0-9]{32}|h-[0-9]{19})", cursor)
            if not match or int(match[1]) > before_time:
                raise HTTPException(400, "Invalid cursor")
            before_time, before_id = int(match[1]), match[2]
        return respond(await asyncio.to_thread(calls_page, metadata, before_time, before_id))

    async def invocation(request):
        call_id = request.path_params["call_id"]
        if not re.fullmatch(r"i-[a-f0-9]{32}|h-[0-9]{19}", call_id):
            raise HTTPException(404, "Invocation not found")
        if call_id.startswith("h-") and int(call_id[2:]) > 2**63 - 1:
            raise HTTPException(404, "Invocation not found")
        saved = await asyncio.to_thread(call_detail, metadata, call_id)
        if saved is None:
            raise HTTPException(404, "Invocation not found")
        return respond(saved)

    usage = UsageTotals()

    async def overview(request):
        activity_data = await asyncio.to_thread(metadata.execution_activity)
        return respond(
            {
                "usage": await asyncio.to_thread(usage.read, metadata),
                "chatgpt": await asyncio.to_thread(chatgpt_status, application.settings),
                "research": await asyncio.to_thread(research_overview, metadata),
                "activity": activity_data,
                "month": [d for d in activity_data["days"] if d["day"][:7] == activity_data["days"][-1]["day"][:7]],
                "recent": await asyncio.to_thread(
                    metadata.list_runs, RunFilters(since="24h", page_size=6, archive="all")
                ),
                "states": (
                    await asyncio.to_thread(
                        metadata.list_runs, RunFilters(since="all", page_size=1, archive="all")
                    )
                )["counts"],
                "schedules": document(await DBOS.list_schedules_async()),
                "resolutions": await asyncio.to_thread(metadata.pending_resolutions),
                "focused_papers": await asyncio.to_thread(focused_overview, application.tasks.index),
                "queues": await asyncio.to_thread(metadata.queues),
            }
        )

    return [
        Route("/panel/runs", runs),
        Route("/panel/calls", calls),
        Route("/panel/calls/{call_id}", invocation),
        Route("/panel/runs/{workflow_id}/activity", report),
        Route("/panel/overview", overview),
        Route("/panel/runs/{workflow_id}", detail),
    ]
