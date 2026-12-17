"""Use the project-owned revision instructions to revise whole notebooks from feedback.

The model proposes complete text for affected roles. The workflow owns storage,
conflict detection and the durable link to the human decision.
"""
import asyncio
import json
from pydantic_ai import Agent, NativeOutput
from pydantic_ai.models.openai import OpenAIResponsesModelSettings
from assistant.components.data.memory.models import MemoryRevision
from logger import trace_call
from plugins._shared.chatgpt import resolve_model
from plugins._shared.local.observe import run_agent


class MemoryReviewer:
    def __init__(self, options):
        settings = OpenAIResponsesModelSettings()
        effort = options.get("memory_reviewer_effort", options.get("proposer_effort"))
        if effort:
            settings["openai_reasoning_effort"] = effort
        self.timeout = float(options.get("proposer_timeout_seconds", 180))
        model = options.get("memory_reviewer_model") or options["proposer_model"]
        self.agent = Agent(resolve_model(model), model_settings=settings, output_type=NativeOutput(MemoryRevision))

    @trace_call("component", "memory_reviewer.review")
    async def review(self, feedback, earlier, notes, instructions):
        prompt = json.dumps({"human_review": feedback.model_dump(), "prior_observations": earlier,
                             "current_notes": {n.role: n.content for n in notes}}, ensure_ascii=False)
        async with asyncio.timeout(self.timeout) as deadline, self.agent:
            result = await run_agent(self.agent, prompt, instructions=instructions + "\nMaintain only supplied Organizer and Proposer notebooks, within 4,000 characters each. Return complete text for changed roles, null for unchanged roles, empty string when last preference is withdrawn. Put provenance and reason in review result. Application owns permissions, tools, role definitions and approval requirements.", deadline=deadline)
        return result.output
