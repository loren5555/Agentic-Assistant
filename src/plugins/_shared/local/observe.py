"""Capture PydanticAI's application-side request and response boundary."""

from pydantic_ai.capabilities import AbstractCapability
from pydantic_ai.exceptions import ModelHTTPError

from assistant.runtime.invocations import invocation, now_ms, observation, error_data
from plugins._shared.chatgpt import ChatGPTAuthError

_REQUEST_PARTS = {"system-prompt", "user-prompt", "tool-return", "retry-prompt"}
_RESPONSE_PARTS = {"text", "tool-call", "native-tool-call", "native-tool-return", "builtin-tool-call", "builtin-tool-return"}


def _usage(usage):
    if not usage.has_values():
        return None
    data = {"input_tokens": usage.input_tokens, "output_tokens": usage.output_tokens}
    if usage.cache_read_tokens:
        data["cached_input_tokens"] = usage.cache_read_tokens
    return data


def _parts(parts, allowed):
    selected = []
    for part in parts:
        if part.part_kind in allowed:
            selected.append({"kind": part.part_kind, **{
                key: getattr(part, key) for key in ("content", "args", "tool_name", "tool_call_id", "outcome")
                if hasattr(part, key)
            }})
    return selected


class ObserveRequests(AbstractCapability):
    """A per-run capability records actual rounds without mutating model requests."""

    def __init__(self, trace, deadline):
        self.trace = trace
        self.deadline = deadline

    def observed_error(self, error):
        if self.deadline is not None and self.deadline.expired():
            return TimeoutError(str(error))
        return error

    def observe_request(self, context):
        trace = self.trace
        parameters = context.model_request_parameters
        parts = _parts(context.messages[-1].parts, _REQUEST_PARTS)
        # A later request carries tool results back to the model. Associate each
        # with the observed invocation that selected that tool.
        results = {part.get("tool_call_id"): part for part in parts
                   if part["kind"] in {"tool-return", "retry-prompt"} and part.get("tool_call_id")}
        for round in trace.detail["turns"]:
            for tool in round.get("tool_calls", []):
                if result := results.get(tool.get("id")):
                    tool["result"] = trace.bounded(result.get("content"))
                    tool["status"] = result.get("outcome") or result["kind"]
                    if result["kind"] == "tool-return" and tool.get("kind") != "output":
                        tool["executed"] = True
        instructions = [part.content for part in parameters.instruction_parts or []]
        tools = [
            {"name": tool.name, "description": tool.description, "schema": tool.parameters_json_schema,
             "kind": tool.kind, "visibility": parameters.visibility_of(tool.name)}
            for tool in parameters.declared_tool_defs.values()
        ]
        tools.extend({"name": tool.kind, "kind": "provider_native", "configuration": trace.bounded(tool)}
                     for tool in parameters.native_tools)
        schema = parameters.output_object
        turn = trace.append_turn({"input": parts, "instructions": instructions,
                                 "tools_available": tools, "output_schema": schema, "tool_calls": []})
        if turn and turn["number"] == 1:
            trace.detail.update(input=turn["input"], instructions=turn["instructions"],
                                tools_available=turn["tools_available"], output_schema=turn["output_schema"],
                                coverage={"input": "request", "instructions": "request",
                                          "tools_available": "request", "model_output": "unknown"})
        return turn

    async def wrap_model_request(self, ctx, *, request_context, handler):
        trace = self.trace
        turn = None
        with observation():
            turn = self.observe_request(request_context)
        with observation():
            trace.save(provider=request_context.model.system, model=request_context.model.model_name)
        try:
            response = await handler(request_context)
        except BaseException as error:
            with observation():
                if turn is not None:
                    turn.update(error=trace.bounded(error_data(self.observed_error(error))),
                                duration_ms=now_ms() - turn["time"])
                    trace.save()
            raise
        with observation():
            output = trace.bounded(_parts(response.parts, _RESPONSE_PARTS))
            usage = _usage(response.usage)
            definitions = request_context.model_request_parameters.tool_defs
            calls = []
            for part in output:
                if part["kind"] not in {"tool-call", "native-tool-call", "builtin-tool-call"}:
                    continue
                name = part["tool_name"]
                definition = definitions.get(name)
                calls.append({"name": name, "id": part.get("tool_call_id"), "arguments": part.get("args"),
                              "kind": definition.kind if definition else part["kind"]})
            results = {part.get("tool_call_id"): part for part in output
                       if part["kind"] in {"native-tool-return", "builtin-tool-return"}}
            for call in calls:
                if call["id"] in results:
                    returned = results[call["id"]]
                    call["result"] = returned.get("content")
                    call["status"] = returned.get("outcome")
                    if isinstance(call["result"], dict) and call["result"].get("status"):
                        call["status"] = call["result"]["status"]
                    call["executed"] = call["status"] not in ("denied", "skipped")
            trace.tools = list(dict.fromkeys([*trace.tools, *(call["name"] for call in calls)]))
            trace.detail.update(model_output=output)
            trace.detail.setdefault("coverage", {})["model_output"] = "response"
            if usage:
                for key, count in usage.items():
                    trace.usage[key] = trace.usage.get(key, 0) + count
            if turn is not None:
                turn.update(output=output, tool_calls=calls, usage=usage, duration_ms=now_ms() - turn["time"])
            trace.save(provider=response.provider_name, model=response.model_name)
        return response


async def _run(agent, prompt, **kwargs):
    """Distinguish plan-wide access failures from unusable candidate content."""
    try:
        return await agent.run(prompt, **kwargs)
    except ModelHTTPError as error:
        if agent.model.system != "openai-chatgpt" or error.status_code not in (401, 403):
            raise
        if error.status_code == 401:
            raise ChatGPTAuthError("ChatGPT 登录已失效，请运行 agentic-assistant login codex。") from None
        raise ChatGPTAuthError("ChatGPT 拒绝访问，请检查套餐和所选模型的权限。") from None


async def run_agent(agent, prompt, *, deadline=None, **kwargs):
    """Run the same agent and retain details only inside a live durable step."""
    trace = invocation("pydantic-ai")
    if trace is None:
        return await _run(agent, prompt, **kwargs)
    observer = ObserveRequests(trace, deadline)
    capabilities = [*(kwargs.pop("capabilities", None) or []), observer]
    try:
        result = await _run(agent, prompt, capabilities=capabilities, **kwargs)
    except BaseException as error:
        with observation():
            trace.finish(error=observer.observed_error(error))
        raise
    with observation():
        trace.finish(result=result.output)
    return result
