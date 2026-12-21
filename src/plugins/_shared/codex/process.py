"""Read optional Codex execution telemetry independently of business results."""

import json

from assistant.runtime.records import ExecutionProcess


def _omit_tool_media(item: dict) -> None:
    """Remove attachments and binary results before building an execution record."""
    result = item.get("result")
    if str(item.get("tool", "")).split("__")[-1] == "illustrate":
        arguments = item.get("arguments")
        if isinstance(arguments, str):
            try:
                arguments = json.loads(arguments)
            except json.JSONDecodeError:
                arguments = None
        item["arguments"] = {key: arguments[key] for key in ("commission", "format")
                             if isinstance(arguments, dict) and key in arguments}
        attachments = arguments.get("attachments") if isinstance(arguments, dict) else None
        if isinstance(attachments, list):
            kinds = {"text", "file", "url", "source_figure", "image", "preview"}
            item["arguments"]["attachment_count"] = len(attachments)
            item["arguments"]["attachment_types"] = [
                entry["kind"] for entry in attachments[:8] if isinstance(entry, dict)
                and isinstance(entry.get("kind"), str) and entry["kind"] in kinds
            ]
        if item.get("error"):
            item["error"] = "Illustration tool failed"
        # MCP argument validation errors may echo a fragment of the submitted data.
        if isinstance(result, dict) and (result.get("isError") or result.get("is_error")):
            result["content"] = [{"type": "text", "text": "Illustration tool failed"}]
    if isinstance(result, dict) and isinstance(result.get("content"), list):
        result["content"] = [part for part in result["content"]
                             if not isinstance(part, dict) or part.get("type") not in {"image", "audio"}]


def read_process(output: str, *, model: str | None = None) -> ExecutionProcess:
    """Collect JSON events and token usage from Codex stdout.

    Args:
        output: Codex stdout, possibly containing non-JSON diagnostic lines.

    Returns:
        Ordered event objects and the last available completed-turn usage.
        Inline tool media are omitted. Unknown event types are preserved.
    """
    events = []
    usage = {}

    for line in output.splitlines():
        if not line.strip():
            continue

        # Telemetry noise must not invalidate an otherwise valid result file.
        try:
            event = json.loads(line)
        except json.JSONDecodeError:
            continue

        if not isinstance(event, dict):
            continue

        item = event.get("item")
        if isinstance(item, dict) and item.get("type") == "mcp_tool_call":
            _omit_tool_media(item)
        events.append(event)

        if event.get("type") == "turn.completed":
            reported_usage = event.get("usage")
            if isinstance(reported_usage, dict) and reported_usage:
                usage = reported_usage

    process = ExecutionProcess(provider="Codex", model=model, events=events, usage=usage)
    return process
