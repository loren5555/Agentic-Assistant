"""Translate CLI observations into safe local invocation details."""

from assistant.runtime.web_search import source_links


def _mcp_result(result):
    """Keep source text and structured findings without inline binary previews."""
    if not isinstance(result, dict) or not isinstance(result.get("content"), list):
        return result
    content = [part for part in result["content"]
               if not isinstance(part, dict) or part.get("type") not in {"image", "audio"}]
    return {**result, "content": content}


def cli_started(trace, *, prompt, model, schema=None, tool_configuration=None):
    """Save what the application gave the CLI; provider-side instructions are opaque."""
    trace.detail.update(input=trace.bounded(prompt), output_schema=trace.bounded(schema),
                        tool_configuration=trace.bounded(tool_configuration),
                        coverage={"input": "cli_input", "instructions": "unknown",
                                  "tools_available": "unknown", "model_output": "unknown"})
    trace.save(provider="Codex", model=model)


def cli_events(trace, process):
    """Record visible commands/searches/tool outcomes and messages, omitting reasoning items."""
    turn = None
    indexed = {}

    def append_turn():
        return trace.append_turn({"time": None, "tool_calls": [], "output": []})

    for event in process.events:
        kind = event.get("type")
        if kind == "turn.started":
            turn = append_turn()
            indexed = {}
        elif kind in {"turn.completed", "turn.failed"}:
            if turn is None:
                turn = append_turn()
            if turn is not None:
                if usage := event.get("usage"):
                    turn["usage"] = trace.bounded(usage)
                if error := event.get("error"):
                    turn["error"] = trace.bounded(error)
        elif kind in {"item.started", "item.updated", "item.completed"}:
            item = event.get("item")
            if not isinstance(item, dict):
                continue
            item_type = item.get("type")
            if item_type not in {"agent_message", "web_search", "mcp_tool_call", "command_execution"}:
                continue
            if turn is None:
                turn = append_turn()
            if turn is None:
                continue
            if item_type == "agent_message":
                if kind == "item.completed" and isinstance(item.get("text"), str):
                    message = trace.bounded(item["text"])
                    if len(turn["output"]) < 48:
                        turn["output"].append(message)
                    else:
                        trace.detail["truncated"] = True
                    trace.detail.update(model_output=message)
                    trace.detail["coverage"]["model_output"] = "cli_events"
                continue
            identity = item.get("id")
            observed = indexed.get(identity) if identity else None
            if observed is None:
                if len(turn["tool_calls"]) >= 48:
                    trace.detail["truncated"] = True
                    continue
                observed = {"name": item.get("tool") or item_type, "id": identity, "kind": item_type}
                turn["tool_calls"].append(observed)
                if identity:
                    indexed[identity] = observed
            for field, aliases in (
                ("arguments", ("arguments", "action", "query", "command")),
                ("result", ("result", "aggregated_output", "output", "error")),
                ("status", ("status", "exit_code")),
            ):
                for alias in aliases:
                    if alias in item and item[alias] is not None:
                        value = item[alias]
                        if item_type == "mcp_tool_call" and alias == "result":
                            value = _mcp_result(value)
                        observed[field] = trace.bounded(value)
                        break
            if item_type == "mcp_tool_call":
                result = item.get("result")
                if item.get("error") or (isinstance(result, dict) and
                                         (result.get("is_error") or result.get("isError"))):
                    observed["status"] = "failed"
            if item_type == "web_search":
                for field in ("query", "error"):
                    if item.get(field):
                        observed[field] = trace.bounded(item[field])
                if isinstance(item.get("sources"), list):
                    observed["sources"] = trace.bounded(source_links(item["sources"]))
                if item.get("error") and not item.get("status"):
                    observed["status"] = "failed"
                observed["executed"] = kind == "item.completed"
            if observed["name"] not in trace.tools and len(trace.tools) < 48:
                trace.tools.append(observed["name"])
    if process.usage:
        trace.usage = {key: value for key, value in process.usage.items() if isinstance(value, int)}
    trace.detail["coverage"]["tool_calls"] = "cli_events"
    trace.save()
