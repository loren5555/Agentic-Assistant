"""Project provider-observed searches without interpreting generated prose."""

import json


def source_links(sources: list) -> list[dict]:
    """Limit provider source lists to their visible titles and addresses."""
    return [
        {k: source[k] for k in ("url", "title") if isinstance(source.get(k), str)}
        for source in sources if isinstance(source, dict) and isinstance(source.get("url"), str)
    ]


def _action(arguments: object) -> dict:
    """Normalize structured actions and the older CLI query string."""
    if isinstance(arguments, dict):
        return arguments
    if not isinstance(arguments, str) or not arguments:
        return {}
    if arguments.lstrip().startswith("{"):
        try:
            return json.loads(arguments)
        except (ValueError, RecursionError):
            return {}
    return {"query": arguments}


def _search(call: dict) -> dict:
    """Keep provider status separate from the enclosing model invocation."""
    args = _action(call.get("arguments"))
    result = call.get("result")
    data = result if isinstance(result, dict) else {}
    queries = args.get("queries")
    queries = [q for q in queries if isinstance(q, str) and q] if isinstance(queries, list) else []
    query = args.get("query") or call.get("query")
    if isinstance(query, str) and query and not queries and args.get("type") in (None, "search"):
        queries.append(query)
    kind = args.get("type") or ("search" if queries else "unknown")
    search = {"id": call.get("id"), "action": kind}
    if queries:
        search["queries"] = queries
    for field in ("url", "pattern"):
        if isinstance(args.get(field), str):
            search[field] = args[field]

    error = call.get("error") or data.get("error")
    status = data.get("status") or call.get("status")
    if not status and error:
        status = "failed"
    if not isinstance(status, str):
        status = "ended" if call.get("executed") or result is not None else "unconfirmed"
    search["status"] = status
    if status in ("failed", "error", "denied", "interrupted") and not error:
        error = data.get("message") if data else result
    if isinstance(error, dict):
        error = error.get("message") or error.get("code")
    if isinstance(error, str):
        search["error"] = error

    sources = data.get("sources") or data.get("results") or args.get("sources") or call.get("sources")
    if not sources:
        sources = [data] if data.get("url") else result
    if isinstance(sources, list):
        search["sources"] = source_links(sources)
    return search


def web_searches(turns: list) -> list[dict]:
    """Only report actual CLI or native tool events, including incomplete calls."""
    return [
        _search(call)
        for turn in turns or [] if isinstance(turn, dict)
        for call in turn.get("tool_calls") or [] if isinstance(call, dict)
        if call.get("kind") == "web_search" or (
            call.get("kind") in ("native-tool-call", "builtin-tool-call")
            and call.get("name") == "web_search"
        )
    ]
