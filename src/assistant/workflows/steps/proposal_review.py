"""Write human review copy after routing, without changing the decision payload."""

from copy import deepcopy

from assistant.components.coordination.proposer.models import Proposal
from assistant.components.data.sources.models import SourceMaterial
from assistant.components.execution.writer.models import WritingRequest
from assistant.components.coordination.proposer.review import (
    RESERVED_REVIEW_TEXT, approval_scope, fallback_review,
)
from logger import get_logger, trace_call

logger = get_logger("workflows.proposal_review")


@trace_call("component", "write_proposal")
async def write_proposal(services, source: SourceMaterial, proposal: Proposal, *,
                         conflict: dict | None = None) -> Proposal:
    """Checkpoint only the Writer's title and review prose alongside the original routed task."""
    scope = approval_scope(proposal)
    if conflict is None:
        materials = {"source": source.context_data, "proposal": proposal.context_data}
        if proposal.selected_action:
            materials["capability"] = proposal.selected_action.description
    else:
        materials = conflict
    request = WritingRequest(title=proposal.title, format="proposal", requirements=scope,
                             materials=deepcopy(materials), full_text_verified=source.full_text_verified)
    logger.info("Writer preparing proposal for review: title=%r kind=%s.", proposal.title, proposal.kind)
    try:
        manuscript = await services.writer.write(request)
        title, body = manuscript.summary.strip(), manuscript.content.strip()
        if (not manuscript.ready_to_publish or manuscript.illustrations or manuscript.illustration_requests
                or not body or not title or len(title) > 160 or "\n" in title or RESERVED_REVIEW_TEXT.search(title + "\n" + body)):
            raise ValueError("Writer did not return a usable text-only proposal")
        if proposal.selected_action and proposal.selected_action.id == "plan" and not any(
                word in title for word in ("计划", "方案", "规划", "设计", "plan")):
            title = fallback_review(source, proposal)[0]
    except Exception:
        logger.warning("Writer unavailable for %r. Publishing the verified review summary.", proposal.title,
                       exc_info=True)
        title, body = fallback_review(source, proposal)
        if conflict:
            body = conflict["comparison"]
    evidence = conflict["comparison"] if conflict and conflict["comparison"] != body else ""
    return proposal.model_copy(update={
        "review_title": title, "review_text": body, "review_scope": scope, "review_evidence": evidence,
    })
