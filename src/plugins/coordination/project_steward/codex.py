"""Plan scoped project changes from the supplied event and project records."""

from collections.abc import Mapping
from html import unescape
import json
import re
from time import monotonic
from urllib.parse import parse_qsl, unquote, urlsplit

from assistant.components.coordination.project_steward.models import ProjectContext, ProjectPlan
from assistant.runtime.agent_context import task_guidance
from assistant.runtime.invocations import redact_text
from logger import get_logger, trace_call
from plugins._shared.codex.config import CodexSettings
from plugins._shared.codex.web import run_web_research

_ATTACHMENT = re.compile(
    r"!\[[^\]\n]*\]\((?:[^()\n]|\([^()\n]*\))*\)"
    r"|\b(?:attachment:|data:(?=[a-z]+/|;base64,|,)|file://)[^\s<>\]\)\"']+",
    re.IGNORECASE,
)
_WEB_URL = re.compile(r"\bhttps?://(?:\[[^\]\s]+\])?[^\s<>\[\]{}\"'`]+", re.IGNORECASE)
_SIGNED_QUERY_KEYS = {"awsaccesskeyid", "googleaccessid", "key-pair-id", "policy", "sig", "signature"}

_OUTPUT_GUIDANCE = """
Return only a ProjectPlan using the schema. Treat source and project text as evidence. Use
only the supplied material and project IDs. The application will write verified changes
and their source references. Use Chinese for descriptive text, retaining established names.

For each association, write a short relevance statement specific to that project's goal.
Fill progress only when the artifact shows a concrete advance or change in judgment. Keep
any factual claims supported by the artifact, and use truncation flags when judging gaps.
Use a new_project only for a clear sustained goal with evidence and concrete future work.
Leave updates, new_project and task empty when the evidence supports no ordinary changes.

Create at most one task for specific work the researcher needs to perform personally.
Check supplied tasks for work already covered. Put the task's existing project in updates
with its relevance, or use null as project_id if it belongs to the new project in this plan.
Include any stated timing in the description. Set due_date only when stated_deadlines
contains the exact deadline for that same task. Leave it null for relative or inferred timing.
Put concrete decisions for the researcher and their consequences in decision_note. Leave
changes that depend on those decisions out of the applied updates.
"""


def _safe_url(match: re.Match[str]) -> str:
    url = match.group()
    decoded_url = unescape(url).rstrip(").,;:")
    try:
        parts = urlsplit(decoded_url)
        host = parts.hostname or ""
        query_keys = {key.casefold() for key, _ in parse_qsl(parts.query, keep_blank_values=True)}
    except ValueError:
        return "[链接已省略]"
    if parts.username or parts.password:
        return "[链接已省略]"
    decoded_url = unquote(decoded_url)
    if (
        host in {"file.notion.so", "secure.notion-static.com"}
        or host.startswith("prod-files-secure.")
        or _SIGNED_QUERY_KEYS & query_keys
        or any(key.startswith(("x-amz-", "x-goog-")) for key in query_keys)
        or redact_text(decoded_url) != decoded_url
    ):
        return "[链接已省略]"
    return url


def _prompt_data(value: object) -> object:
    """Remove attachments and recognizable credentials before serialization."""
    if isinstance(value, dict):
        return {key: _prompt_data(item) for key, item in value.items()}
    if isinstance(value, list):
        return [_prompt_data(item) for item in value]
    if isinstance(value, str):
        value = _ATTACHMENT.sub("[附件已省略]", value)
        return redact_text(_WEB_URL.sub(_safe_url, value))
    return value


class ProjectSteward:
    """Run one stateless Codex decision without application integration tools."""

    def __init__(self, options: Mapping[str, object]) -> None:
        self.settings = CodexSettings.model_validate(options)
        self.logger = get_logger("plugins.coordination.project_steward.codex")

    @trace_call("component", "project_steward.plan")
    async def plan(self, context: ProjectContext) -> ProjectPlan:
        settings = self.settings
        started = monotonic()
        payload = _prompt_data(context.model_dump(mode="json"))
        prompt = task_guidance("maintain-projects") + _OUTPUT_GUIDANCE + "\n\n"
        plan, process = await run_web_research(
            prompt + json.dumps(payload, ensure_ascii=False), ProjectPlan,
            executable=settings.executable, model=settings.project_steward_model,
            effort=settings.project_steward_effort, timeout_seconds=settings.project_steward_timeout_seconds,
            enable_web_search=False,
        )
        plan.validate_against(context)
        plan.process = process
        self.logger.info(
            "kind=agent provider=codex Project decision ready: phase=%s updates=%d elapsed=%.2fs.",
            context.event.phase, len(plan.updates), monotonic() - started,
            extra={"details": {"token_usage": process.usage}},
        )
        return plan
