"""Extract public topics without giving search tools access to private records."""

import asyncio
import json

from pydantic_ai import Agent, NativeOutput

from assistant.components.recommendations.focused import FocusedIdeaContext, FocusedSearchPlan
from assistant.runtime.agent_context import load_instructions
from logger import get_logger, trace_call
from plugins._shared.chatgpt import resolve_model
from plugins._shared.local.observe import run_agent

logger = get_logger("plugins.recommendations.collector.topics")


@trace_call("component", "collector.extract_tracking_topics")
async def extract_tracking_topics(context: FocusedIdeaContext, options, timeout: float) -> FocusedSearchPlan:
    """Use the existing local model without web or scholarly search capabilities."""
    logger.info("Collector public topic extraction started: purpose=tracking timeout_seconds=%s.", timeout)
    model = resolve_model(str(options.get("recommendation_model") or options["worker_model"]))
    agent = Agent(model, output_type=NativeOutput(FocusedSearchPlan),
                  instructions=load_instructions("extract-tracking-topics"))
    material = {"idea": context.research_record(), "public_topic": context.public_topic}
    async with asyncio.timeout(timeout) as deadline:
        async with agent:
            response = await run_agent(agent, json.dumps(material, ensure_ascii=False), deadline=deadline)
    logger.info(
        "Collector public topic extraction completed: purpose=tracking groups=%d.",
        len(response.output.groups), extra={"details": {"usage": response.usage}},
    )
    return response.output
