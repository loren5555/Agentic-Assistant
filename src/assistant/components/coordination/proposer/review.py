"""Present the routed decision independently of the execution payload."""

import re

from assistant.components.coordination.proposer.models import Proposal
from assistant.components.data.sources.models import SourceMaterial

_DELIVERY = {
    "plan": "本次只制定方案，交你验收。方案通过后会另提执行申请，获批后才开始实施。",
    "run_experiment": "按已验收方案执行实验，保留程序与测量记录，交付实验报告。",
    "investigate_literature": "通过 AMiner 调研学术文献，交付附参考文献的调研报告。",
    "investigate_question": "查证公开资料，交付有证据和来源链接的回答。",
    "propose_direction": "根据现有材料提出研究方向，说明依据和可继续调查的问题。",
    "answer_directly": "依据已有知识和所给材料直接回答。",
    "complete_task": "使用所给材料完成这项任务并交付结果。",
    "organize_material": "将所给材料整理成阅读笔记或参考资料，遵循委托的材料范围，按需核对公开的一手来源。",
}
RESERVED_REVIEW_TEXT = re.compile(r"## (?:Material to retain|External report)|\{\{illustration|Workflow:|"
                       r"(?<![\w/])[0-9a-f]{8}-?[0-9a-f]{4}-?[0-9a-f]{4}-?[0-9a-f]{4}-?[0-9a-f]{12,}(?!\w)", re.I)


def approval_scope(proposal: Proposal) -> str:
    """Explain the capability actually awaiting approval, independent of the long-term goal."""
    if proposal.kind == "clarification":
        return "请补充信息。答复将用于重新提案，执行前还会请你审批。"
    if proposal.kind == "retention":
        artifact = proposal.retention
        if artifact.target_idea_page_id:
            return "将下方审定的内容追加到指定的 Idea。"
        return "将下方审定的内容保存为 Spark。" if artifact.kind == "spark" else "根据下方审定的内容新建 Idea。"
    if proposal.kind == "resolution":
        return getattr(proposal, "review_scope", "") or "按当前要求重新核对保留的工作，执行新任务前需另行审批。"
    action = proposal.selected_action
    if action is None:
        return "执行方式尚未确定，请申请修订。"
    return _DELIVERY.get(action.id, action.description)


def concise(text: str, limit: int = 240) -> str:
    """Keep fallback excerpts short and free of reserved page controls."""
    line = " ".join(RESERVED_REVIEW_TEXT.sub("", text).split())
    return line[:limit] + "…" if len(line) > limit else line


def fallback_review(source: SourceMaterial, proposal: Proposal) -> tuple[str, str]:
    """Supply a reviewable decision when generation fails or an old checkpoint has no prose."""
    subject = concise(source.title or proposal.title, 85)
    if proposal.kind == "clarification":
        return f"请补充信息 · {subject}", "\n\n".join(map(concise, proposal.questions))
    if proposal.kind == "retention":
        return f"是否留存 · {subject}", concise(proposal.retention.reason)
    if proposal.kind == "resolution":
        return f"如何继续 · {subject}", "缺少完整的前后对照，请核对来源和已有工作后决定是否继续。"
    if proposal.selected_action and proposal.selected_action.id == "plan":
        return f"是否制定方案 · {subject}", concise(proposal.purpose or proposal.understanding)
    return f"是否批准 · {concise(proposal.title, 85)}", "\n\n".join(dict.fromkeys(
        concise(part) for part in (proposal.purpose, proposal.reason) if part.strip()))
