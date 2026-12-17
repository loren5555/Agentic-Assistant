"""Keep model invocation observations in a private local SQLite sidecar."""

import asyncio
from contextlib import closing, contextmanager
from dataclasses import fields, is_dataclass
from datetime import date, datetime
import json
from math import isfinite
import os
from pathlib import Path
import re
import sqlite3
from time import time_ns
from uuid import uuid4

from dbos import DBOS
from pydantic import BaseModel

from assistant.runtime.web_search import web_searches
from logger import get_logger
from logger.call_context import current_call_path

FILENAME = "invocations.sqlite"
MAX_TURNS = 24
MAX_ITEMS = 48
MAX_TEXT = 24000
MAX_DETAIL = 180000
REDACTED = "[redacted]"

_SECRET_KEY = re.compile(
    r"^(?:.*[_-])?(?:authorization|cookie|set[_-]?cookie|(?:api|access|private|secret)[_-]?key|"
    r"password|passphrase|secret|(?:access|refresh|auth|id|session)[_-]?token|token|credentials|"
    r"environment|env|headers|client[_-]?secret)$", re.I,
)
_SECRET_VALUE = re.compile(
    r"-----BEGIN [A-Z ]*PRIVATE KEY-----[\s\S]*?(?:-----END [A-Z ]*PRIVATE KEY-----|$)|"
    r"\b(?:sk-[A-Za-z0-9_-]{12,}|(?:gh[pousr]_|github_pat_|ntn_|xox[baprs]-|AKIA|AIza)"
    r"[A-Za-z0-9_-]{12,}|eyJ[A-Za-z0-9_-]{8,}\.[A-Za-z0-9_-]+\.[A-Za-z0-9_-]+)\b|"
    r"\b(?:Bearer|Basic)\s+[A-Za-z0-9._~+/=-]{6,}|://[^/\s:@]+:[^/\s@]+@", re.I,
)
_SECRET_ASSIGNMENT = re.compile(
    r"""(?<![\w-])(?P<key>[\w-]*(?:authorization|cookie|api[_-]?key|access[_-]?key|secret[_-]?key|password|"""
    r"""passphrase|secret|token|credentials)["']?\s*(?:[:=]|%3[dD])\s*)"""
    r"""(?:\[redacted\]|"(?:\\.|[^"\\])*"|'(?:\\.|[^'\\])*'|(?:Bearer|Basic)\s+[^\s,;&\]}]+|[^\s,;&\]}]+)""",
    re.I,
)
_directory: Path | None = None
logger = get_logger("runtime.invocations")


def configure_invocations(directory: Path) -> None:
    """Bind the trace writer before the application launches DBOS."""
    global _directory
    _directory = directory


def _mask_text(value: str) -> str:
    value = _SECRET_VALUE.sub(REDACTED, value)
    return _SECRET_ASSIGNMENT.sub(lambda match: match["key"] + REDACTED, value)


def _mask_json(value):
    if isinstance(value, dict):
        return {key: REDACTED if _SECRET_KEY.fullmatch(key) else _mask_json(item)
                for key, item in value.items()}
    if isinstance(value, list):
        return [_mask_json(item) for item in value]
    return _mask_text(value) if isinstance(value, str) else value


def redact_text(value: str) -> str:
    """Apply structured redaction to complete JSON prompts, including escaped keys."""
    stripped = value.lstrip()
    start = len(value) - len(stripped) if stripped.startswith(("{", "[")) else value.rfind("\n\n{") + 2
    if start >= 0 and len(value) <= 256000 and value[start:start + 1] in {"{", "["}:
        try:
            data = json.loads(value[start:])
            selected = _mask_json(data)
            if selected != data:
                return _mask_text(value[:start]) + json.dumps(selected, ensure_ascii=False)
            return _mask_text(value[:start]) + value[start:]
        except (ValueError, RecursionError):
            pass
    return _mask_text(value)


class BoundedPayload:
    """Redact named fields and common credential formats before writing payloads."""

    def __init__(self, limit=MAX_DETAIL) -> None:
        self.remaining = limit
        self.truncated = False

    def _text(self, value, length=MAX_TEXT):
        # Inspect only the retained prefix, with some extra room to recognize secrets at its edge.
        redacted = redact_text(value if len(value) <= 256000 else value[:length + 1024])
        available = min(self.remaining, length)
        self.remaining -= min(available, len(redacted))
        if len(value) > length + 1024 or len(redacted) > available:
            self.truncated = True
            return redacted[:available] + "…"
        return redacted

    def clean(self, value, depth=0):
        if self.remaining <= 0 or depth > 14:
            self.truncated = True
            return None
        if isinstance(value, str):
            # Retain the actual application-side string, including its message formatting.
            return self._text(value)
        self.remaining -= 12
        if isinstance(value, bool) or value is None:
            return value
        if isinstance(value, (int, float)):
            return value if not isinstance(value, float) or isfinite(value) else None
        if isinstance(value, (date, datetime)):
            return value.isoformat()
        if isinstance(value, BaseModel):
            value = {key: getattr(value, key) for key, field in type(value).model_fields.items()
                     if not field.exclude and hasattr(value, key)}
        elif is_dataclass(value) and not isinstance(value, type):
            value = {field.name: getattr(value, field.name) for field in fields(value)
                     if field.repr and field.name not in {"provider_details", "metadata"}}
        if isinstance(value, dict):
            result = {}
            for index, (key, item) in enumerate(value.items()):
                if index >= MAX_ITEMS or self.remaining <= 0:
                    self.truncated = True
                    break
                key = self._text(str(key), 240)
                if key.lower() in {"process", "routing_process", "failed_processes", "thinking", "reasoning",
                                  "provider_details", "encrypted_content"}:
                    continue
                result[key] = REDACTED if _SECRET_KEY.fullmatch(key) else self.clean(item, depth + 1)
            return result
        if isinstance(value, (list, tuple)):
            result = []
            for index, item in enumerate(value):
                if index >= MAX_ITEMS or self.remaining <= 0:
                    self.truncated = True
                    break
                result.append(self.clean(item, depth + 1))
            return result
        # Do not stringify arbitrary provider or client objects.
        return None


def safe_payload(value):
    return BoundedPayload().clean(value)


def now_ms() -> int:
    return time_ns() // 1_000_000


def error_data(error: BaseException) -> dict:
    return {"type": type(error).__name__, "message": str(error)}


def status_for(error: BaseException):
    if isinstance(error, TimeoutError):
        return "timeout"
    if isinstance(error, asyncio.CancelledError):
        return "cancelled"
    return "error"


def _connect(directory: Path):
    path = directory / FILENAME
    try:
        fd = os.open(path, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
    except FileExistsError:
        pass
    else:
        os.close(fd)
    db = sqlite3.connect(path, timeout=0.03)
    try:
        db.execute("""CREATE TABLE IF NOT EXISTS invocations (
            id TEXT PRIMARY KEY, workflow TEXT NOT NULL, number INTEGER NOT NULL,
            step TEXT, component TEXT, harness TEXT NOT NULL, provider TEXT, model TEXT,
            time INTEGER NOT NULL, ended_at INTEGER, status TEXT NOT NULL,
            attempt INTEGER, tools TEXT NOT NULL, tokens_in INTEGER, tokens_out INTEGER, cached INTEGER,
            detail TEXT NOT NULL
        )""")
        db.execute("CREATE INDEX IF NOT EXISTS invocations_step ON invocations(workflow, number, time)")
        db.execute("CREATE INDEX IF NOT EXISTS invocations_time ON invocations(time DESC, id DESC)")
    except Exception:
        db.close()
        raise
    return db


def remove_workflow_invocations(directory: Path, workflow: str) -> None:
    """Remove one deleted workflow's local trace rows without touching other history."""
    path = directory / FILENAME
    if not path.is_file():
        return
    with closing(sqlite3.connect(path, timeout=2)) as db, db:
        if db.execute("SELECT 1 FROM sqlite_master WHERE name='invocations'").fetchone():
            db.execute("PRAGMA secure_delete=ON")
            db.execute("DELETE FROM invocations WHERE workflow=?", (workflow,))


class Invocation:
    """One agent or CLI run started inside an executing durable step."""

    def __init__(self, directory: Path, workflow: str, number: int, harness: str) -> None:
        self.directory = directory
        self.id = "i-" + uuid4().hex
        self.workflow = workflow
        self.number = number
        path = current_call_path().split(" > ")
        self.step = next((name[5:] for name in reversed(path) if name.startswith("step:")), None)
        self.component = next((name[10:] for name in reversed(path) if name.startswith("component:")), None)
        self.harness = harness
        self.provider = None
        self.model = None
        step = DBOS.step_status
        self.attempt = step.current_attempt + 1 if step and step.current_attempt is not None else (1 if step else None)
        self.time = now_ms()
        self.ended_at = None
        self.status = "running"
        self.usage = {}
        self.tools = []
        self.detail = {"turns": [], "truncated": False}

    def save(self, *, provider=None, model=None) -> None:
        if provider is not None:
            self.provider = provider
        if model is not None:
            self.model = model
        try:
            bounded = BoundedPayload()
            # Preserve outcomes and search evidence even if a long manuscript
            # or repeated request history consumes the rest of the trace.
            priority = {key: self.detail[key] for key in ("error", "ready_to_publish", "missing_material")
                        if key in self.detail}
            if searches := web_searches(self.detail["turns"]):
                summary = BoundedPayload(limit=32000)
                priority["web_searches"] = summary.clean(searches)
                bounded.truncated = summary.truncated
            fields_first = {key: value for key, value in self.detail.items() if key != "turns"}
            data = bounded.clean({**priority, **fields_first, "turns": self.detail["turns"]})
            data["truncated"] = bounded.truncated or self.detail["truncated"]
            with closing(_connect(self.directory)) as db, db:
                db.execute("""INSERT INTO invocations VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)
                    ON CONFLICT(id) DO UPDATE SET provider=excluded.provider, model=excluded.model,
                    ended_at=excluded.ended_at, status=excluded.status, tools=excluded.tools,
                    tokens_in=excluded.tokens_in, tokens_out=excluded.tokens_out, cached=excluded.cached,
                    detail=excluded.detail""",
                    (self.id, self.workflow, self.number, safe_payload(self.step), safe_payload(self.component),
                     self.harness, safe_payload(self.provider), safe_payload(self.model), self.time, self.ended_at,
                     self.status, self.attempt, json.dumps(safe_payload(self.tools)),
                     self.usage.get("input_tokens"), self.usage.get("output_tokens"),
                     self.usage.get("cached_input_tokens", self.usage.get("cache_read_tokens")),
                     json.dumps(data, ensure_ascii=False)))
        except Exception as error:
            logger.warning("Could not save local invocation observation (%s).", type(error).__name__)

    def bounded(self, value):
        payload = BoundedPayload()
        data = payload.clean(value)
        self.detail["truncated"] |= payload.truncated
        return data

    def append_turn(self, turn: dict):
        turns = self.detail["turns"]
        if len(turns) >= MAX_TURNS:
            self.detail["truncated"] = True
            return None
        turn = {"number": len(turns) + 1, "time": now_ms(), **self.bounded(turn)}
        turns.append(turn)
        return turn

    def finish(self, *, error=None, result=None) -> None:
        """Keep a validated draft's decision independent of transport success."""
        self.ended_at = now_ms()
        self.status = status_for(error) if error is not None else "success"
        if error is not None:
            self.detail["error"] = self.bounded(error_data(error))
        elif result is not None:
            if self.component == "writer.write" and isinstance(getattr(result, "ready_to_publish", None), bool):
                self.detail.update(ready_to_publish=result.ready_to_publish,
                                   missing_material=self.bounded(result.missing_material))
            self.detail["result"] = self.bounded(result)
            self.detail.setdefault("coverage", {})["result"] = "validated_agent_output"
        self.save()


@contextmanager
def observation():
    """Keep capture failures out of the workflow and avoid logging payloads."""
    try:
        yield
    except Exception as error:
        logger.warning("Could not capture local invocation details (%s).", type(error).__name__)


def invocation(harness: str) -> Invocation | None:
    """Use real DBOS step context, which cached steps never enter."""
    workflow, number = DBOS.workflow_id, DBOS.step_id
    if _directory is not None and workflow and number is not None:
        with observation():
            return Invocation(_directory, workflow, number, harness)
    return None
