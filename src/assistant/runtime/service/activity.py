"""Project saved DBOS executions into tasks, component actions and reading outcomes.

Only deserialize values read from the local DBOS database. The business report
uses selected domain fields. Historical telemetry is attributed to the step
that produced it, never to later snapshots that copied the result.
"""
from collections import defaultdict
from contextlib import closing
import json
import re
from threading import Lock

from assistant.runtime.invocations import BoundedPayload, safe_payload
from assistant.components.execution.writer.models import Manuscript
from assistant.components.recommendations.recommender.models import visual_details
from assistant.runtime.serialization import ComponentSerializer
from assistant.runtime.web_search import source_links, web_searches
from .metadata import JOB_LABELS, label
from .presentation import error_message
from .step_reports import build_report, clean, saved_url, values
from .trace_store import RECORDED_COLUMNS, attach_invocations, recorded_summary

# Only operations with a user-visible purpose enter the activity timeline.
STEPS = {
    "read_brainstorm_context": ("选择研究起点与历史材料", "研究资料库"),
    "research_brainstorm": ("探索材料之间的联系", "BrainStorm"),
    "assess_brainstorm": ("从报告中选取独立提案", "Proposer"),
    "stage_brainstorm_candidate": ("保留待审批的条目", "研究报告"),

    "revise_notes": ("复盘反馈并修订角色笔记", "Memory Reviewer"),
    "apply_notes": ("保存角色笔记", "Memory"),
    "read_sources": ("读取待处理条目", "来源处理器"),
    "commission_source": ("确定归档作品与写作范围", "Curator"),
    "write_manuscript": ("准备归档成稿", "Writer"),
    "write_result": ("撰写任务报告", "Writer"),
    "write_feed": ("撰写推荐文章", "Writer"),
    "prepare_article": ("准备推荐文章的写作证据", "Evidence Reader"),
    "compose_task": ("根据反馈整理当前任务", "Reconciler"),
    "publish_manuscript": ("编辑并归档成稿", "Publisher"),
    "brief_source": ("摘要来源材料", "Source Briefer"),
    "publish_source_brief": ("归档来源摘要", "Information Publisher"),
    "organize_source": ("整理来源材料", "Information Organizer"),
    "select_project_reviews": ("选择在研 Idea 与项目", "Project Steward"),
    "read_review_evidence": ("查找相关提案与研究材料", "Project Steward"),
    "read_project_context": ("读取项目目标与任务", "Project Steward"),
    "plan_project_event": ("判断材料与项目的关系", "Project Steward"),
    "apply_project_plan": ("保存项目更新和人工任务", "Project Steward"),
    "apply_project_proposal_link": ("关联已提交的 Workbench 提案", "Project Steward"),
    "draft": ("起草提案", "Proposer"), "select_action": ("选择执行方式", "Router"),
    "decide": ("选择执行方式", "Router"), "publish_proposal": ("提交提案", "Workbench"),
    "read_review": ("读取人工审批", "Workbench"), "read_source": ("读取任务来源", "来源处理器"),
    "execute": ("执行已批准的任务", "执行器"), "save_result": ("保存执行结果", "Workbench"),
    "extract": ("提取值得保留的成果", "Curator"), "publish_artifact": ("归档成果", "信息发布器"),
    "acknowledge": ("标记来源已处理", "来源处理器"), "request_input": ("请求补充信息", "Workbench"),
    "accept_plan": ("采纳执行计划", "Workbench"), "close_item": ("结束条目处理", "Workbench"),
    "apply_reconciliation": ("处理反馈并更新来源", "Reconciler"), "save_error": ("记录执行错误", "Workbench"),
    "read_preferences": ("读取推荐方向", "Recommendation Tags"), "read_interests": ("读取研究兴趣", "Research Interests"),
    "collection_brief": ("确定本次检索重点", "Collector"), "collect": ("收集研究候选", "Collector"),
    "prepare_candidate": ("整理单条推荐候选", "Pool Editor"), "source_matches": ("核验来源版本", "Resolver"),
    "resolve_source_change": ("评估来源变更", "Resolver"), "open_resolution": ("提交待裁决事项", "Workbench"),
    "apply_resolution": ("应用人工裁决", "Resolver"), "finish_resolution": ("完成裁决", "Workbench"),
    "discover": ("搜索研究候选", "Discovery"), "prepare_pool_display": ("整理候选与研究方向", "Pool Editor"),
    "refresh_pool": ("更新发现池", "Discovery Pool"), "rank": ("选择精读候选", "Recommender"),
    "read": ("阅读研究证据", "Evidence Reader"), "assess": ("评估推荐价值", "Recommender"),
    "publish": ("发布每日推荐", "Research Feed"), "save_directions": ("保存后续检索方向", "Collector"),
    "save_report": ("汇总每日推荐四栏工作", "Recommender"),
    "read_focused_ideas": ("读取正在跟踪的 Idea", "Notion Ideas"),
    "plan_focused_queries": ("整理 Idea 的检索主题", "Recommender"),
    "extract_tracking_topics": ("提取 Idea 的公开主题", "Collector"),
    "tracking_brief": ("确定主线追踪范围", "Collector"),
    "tracking_batch": ("检查可复用的追踪结果", "Collector"),
    "collect_tracking": ("追踪 Idea 的研究进展", "Collector"),
    "save_tracking_history": ("保存主线检索记录", "Collector"),
    "read_tracking_pool": ("读取发现池中的主线候选", "Discovery Pool"),
    "rank_tracking": ("按主线主题排列候选", "Recommender"),
    "store_tracking_pool": ("将主线书目合入发现池", "Discovery Pool"),
    "search_focused_group": ("检索 Idea 的相关论文", "AMiner / arXiv"),
    "read_focused_evidence": ("阅读相关论文证据", "Evidence Reader"),
    "assess_focused_idea_paper": ("判断论文对 Idea 的帮助", "Recommender"),
    "read_focused_topics": ("读取正在跟踪的问题", "Notion Ideas"),
    "search_focused_topic": ("检索问题的相关论文", "AMiner / arXiv"),
    "assess_focused_paper": ("判断论文对问题的帮助", "Recommender"),
    "should_refresh_focused_papers": ("检查今日 Idea 论文简报", "Idea 论文简报"),
    "write_focused_article": ("撰写 Idea 研究短文", "Writer"),
    "save_focused_papers": ("保存 Idea 论文简报", "Idea 论文简报"),
    "sync_focused_dashboard": ("核验 Notion 简报", "Notion Dashboard"),
    "sync_focused_research_feed": ("同步简报归档", "Focused Research Feed"),
}
RECOMMENDATION_HIGHLIGHTS = (
    "collection_brief", "collect", "save_report", "read_focused_ideas", "tracking_brief", "tracking_batch",
    "collect_tracking", "save_tracking_history", "store_tracking_pool", "save_focused_papers",
)
TRACE_FIELDS = {
    "research_brainstorm": "process", "assess_brainstorm": "process",
    "plan_project_event": "process",
    "draft": "process", "execute": "process", "decide": "process", "select_action": "routing_process",
    "read": "process", "assess": "process", "discover": "process", "collect": "process",
    "collect_tracking": "process",
}
EXECUTORS = {"run_experiment": "Codex 实验执行", "investigate_literature": "AMiner 沉思", "investigate_question": "Investigator", "plan": "Planner", "complete_task": "Task Worker",
             "answer_directly": "Codex 直接回答", "propose_direction": "Direction Proposer", "organize_material": "材料整理执行器"}
FIELDS = {
    "title": "条目", "text": "原始内容", "human_review": "审批", "human_instruction": "人工说明",
    "result_review": "验收", "result_feedback": "验收反馈", "status": "条目状态", "purpose": "目的",
    "action": "任务", "plan": "计划", "questions": "待确认问题", "content": "内容", "expected_result": "预期成果",
    "selected_action_id": "执行方式", "user_intent": "意图", "summary": "摘要", "reason": "依据",
    "notes": "说明", "answer": "回答", "url": "页面", "understanding": "材料解读", "key_points": "要点",
    "findings": "研究发现", "limitations": "局限", "claim": "线索", "next_step": "建议",
    "evidence_level": "证据范围", "destination": "归档位置", "missing_material": "欠缺材料",
    "qualified": "通过筛选", "category": "栏目", "day": "日期", "job": "任务",
    "decision_note": "待研究者决定",
}
def short_name(name):
    return re.sub(r"\.v\d+$", "", name or "").rsplit(".", 1)[-1]


def unpack(raw, encoding):
    if raw is None:
        return None
    try:
        if encoding in (None, "py_pickle"):
            return ComponentSerializer().deserialize(raw)
        if encoding == "portable_json":
            return json.loads(raw)
    except Exception:
        pass
    return Unreadable()


class Unreadable:
    """A stored output that this version cannot interpret."""


def describe(value):
    """Return readable lines only; storage keys and provider envelopes stay internal."""
    if isinstance(value, Unreadable):
        return ["此版本无法读取该历史结果。"]
    if isinstance(value, TimeoutError):
        return [clean(f"TimeoutError: {value}") or "执行超时"]
    if isinstance(value, BaseException):
        return [clean(str(value)) or "执行出错"]
    if isinstance(value, str):
        s = clean(value)
        return [JOB_LABELS.get(s, s)] if s else []
    if isinstance(value, (tuple, list)):
        lines = [f"共 {len(value)} 项"]
        for item in value[:12]:
            title = clean(values(item).get("title")) or clean(item)
            if title:
                lines.append(JOB_LABELS.get(title, title))
        return lines
    obj = values(value)
    lines = []
    for key, caption in FIELDS.items():
        v = obj.get(key)
        if isinstance(v, list):
            v = "、".join(filter(None, (clean(x) for x in v[:12])))
        elif isinstance(v, bool):
            v = "是" if v else "否"
        if text := clean(v):
            lines.append(f"{caption}：{JOB_LABELS.get(text, text)}")
    if "report" in obj and "proposals" in obj:
        if not obj.get("seed"):
            return ["本次未找到待探索的研究材料。"]
        lines.extend(describe(values(obj["seed"]).get("title")))
        lines.extend(describe(obj["report"]))
        if reason := clean(obj.get("assessment")):
            lines.append("提案筛选：" + reason)
        for proposal in obj["proposals"]:
            entry = values(proposal)
            if title := clean(entry.get("title")):
                lines.append("提案：" + title)
                if url := clean(entry.get("url")):
                    lines.append(url)
    if "findings" in obj and "candidates" in obj:
        for candidate in obj["candidates"]:
            entry = values(candidate)
            lines.extend(describe(entry))
            lines.extend(url for url in entry.get("evidence", []) if clean(url))
    for key, caption in (("candidates","候选"), ("published","已发布"), ("selected","入选"), ("artifacts","保留成果")):
        if isinstance(obj.get(key), list):
            lines.append(f"{caption}：{len(obj[key])} 项")
    return lines


def saved_process(step, obj):
    field = TRACE_FIELDS.get(step)
    trace = values(obj.get(field)) if field else {}
    if step in {"collect", "collect_tracking"} and not trace:
        trace = values(values(obj.get("discovery")).get("process"))
    return trace


def event_parts(entry):
    return [part for part in (entry.get("parts") or []) if isinstance(part, dict)]


def call_data(step, obj, role):
    trace = saved_process(step, obj)
    if not (trace.get("events") or trace.get("usage") or (step == "plan_project_event" and trace.get("provider"))):
        return None
    provider = clean(trace.get("provider"))
    model = clean(trace.get("model"))
    tools = []
    for event in trace.get("events", []):
        provider = clean(event.get("provider_name")) or provider
        if not provider:
            if event.get("type") == "aminer.deep_research.completed":
                provider = "AMiner"
            elif event.get("type") in {"thread.started", "turn.completed"}:
                provider = "Codex"
        model = clean(event.get("model_name")) or model
        for part in event_parts(event):
            name = clean(part.get("tool_name"))
            if name and part.get("part_kind") in {"tool-call", "native-tool-call", "builtin-tool-call"}:
                tools.append(name)
        item = values(event.get("item"))
        if event.get("type") == "item.completed" and item.get("type") in {"web_search","mcp_tool_call","command_execution"}:
            tools.append(clean(item.get("tool")) or item["type"])
    usage = trace.get("usage") or {}
    return {"module": role, "provider": provider, "model": model, "tools": list(dict.fromkeys(tools))[:48],
            "tokens_in": usage.get("input_tokens"), "tokens_out": usage.get("output_tokens"),
            "cached": usage.get("cached_input_tokens")}


def describe_error(raw, encoding):
    value = unpack(raw, encoding)
    if isinstance(value, Unreadable):
        if encoding in (None, "py_pickle") and isinstance(raw, str) and raw.startswith("gAS"):
            return [clean(error_message(raw, "无法读取已保存的异常详情"))]
        return ["无法读取已保存的异常详情，请查看服务日志。"]
    return describe(value)


def calling_module(name, obj):
    module = STEPS[name][1]
    return EXECUTORS.get(obj.get("action_id"), module) if name == "execute" else module


def business_step(row, *, report_context=None):
    name = short_name(row["function_name"])
    if name not in STEPS:
        return None
    title, module = STEPS[name]
    value = unpack(row["output"],row["serialization"])
    obj = values(value)
    module = calling_module(name, obj)
    lines = describe(value)
    if name == "publish" and clean(obj.get("detail")):
        lines.append(clean(obj["detail"]))
    if name == "write_feed" and isinstance(value, Manuscript):
        lines.append(clean(visual_details(value, "尚未发布")))
    if name == "save_result":
        result = obj.get("result")
        if values(result).get("delivery_source") == "external":
            title = "接收外部交付成果"
            lines.append("交付来源：外部提交")
        lines += describe(result)
    if name == "organize_source" and isinstance(obj.get("organization"), str):
        try:
            lines = describe(json.loads(obj["organization"])) or lines
        except ValueError:
            pass
    if name == "read_project_context" and row["error"] is None:
        if value is None:
            lines.append("来源已变更")
        elif "projects" in obj:
            lines.append(f"本次可见项目：{len(obj['projects'])} 项")
            if obj.get("projects_truncated"):
                lines.append("项目范围受限，未读取完整项目清单")
            if any(values(entry).get("text_truncated") or values(entry).get("tasks_truncated") for entry in obj["projects"]):
                lines.append("部分项目的正文或任务列表受限")
            if values(obj.get("event")).get("text_truncated"):
                lines.append("触发材料的正文受限")
    if name == "plan_project_event":
        lines = []
        if obj.get("updates"):
            lines.append(f"拟关联项目：{len(obj['updates'])} 项")
        if project := clean(values(obj.get("new_project")).get("title")):
            lines.append(f"拟新增项目：{project}")
        if task := clean(values(obj.get("task")).get("title")):
            lines.append(f"拟新增人工任务：{task}")
    if name == "apply_project_plan" and row["error"] is None:
        statuses = {"updated": "已更新", "no_changes": "无须更新",
                    "source_changed": "来源已变更", "decision_pending": "待研究者决定"}
        lines = [statuses.get(obj.get("status"), "项目已变更，重新读取")]
        lines.extend(f"项目：{url}" for entry in obj.get("project_urls", []) if (url := saved_url(entry)))
        if task_url := saved_url(obj.get("task_url")):
            lines.append(f"人工任务：{task_url}")
        if note := clean(obj.get("decision_note")):
            lines.append(f"待研究者决定：{note}")
    error = describe_error(row["error"], row["serialization"])
    subject = clean(obj.get("title"))
    if name == "read_sources" and isinstance(value, (list, tuple)) and len(value) == 1:
        subject = clean(values(value[0]).get("title"))
    stamp = row["completed_at_epoch_ms"] or row["started_at_epoch_ms"]
    checkpoint = "error" if row["error"] is not None else "saved"
    work = None
    if report_context is not None:
        report_subject, work, report_module = build_report(name, value, lines, error, checkpoint=checkpoint,
                                                           **report_context)
        subject = report_subject or subject
        module = report_module or module
    event_lines = [work["summary"]] if work and work["summary"] and not error else lines
    event_title = f"{title} · {subject}" if work and subject else title
    return {"number": row["function_id"], "action": title, "module": module, "subject": subject,
            "time": stamp, "checkpoint": checkpoint, "report": work,
            "result": lines, "error": error, "call": call_data(name, obj, module),
            "events": step_events(name, row, value, event_title, event_lines, error, stamp)}


def workflow_args(raw, encoding):
    inputs = values(unpack(raw, encoding))
    return [*inputs.get("args", inputs.get("positionalArgs", [])),
            *inputs.get("kwargs", inputs.get("namedArgs", {})).values()]


def item_titles(db, workflow_id):
    row = db.execute("""SELECT w.serialization,coalesce(i.inputs,w.inputs) AS inputs
        FROM workflow_status w LEFT JOIN workflow_input i USING(workflow_uuid)
        WHERE workflow_uuid=?""", (workflow_id,)).fetchone()
    source = item = ""
    if row is None:
        return source, item
    for arg in workflow_args(row["inputs"], row["serialization"]):
        obj = values(arg)
        # Review workflows store source and item together in a state snapshot.
        if "source" in obj and "item" in obj:
            source = clean(values(obj["source"]).get("title"))
            item = clean(values(obj["item"]).get("title"))
        elif ("kind" in obj or "event_id" in obj) and "page_id" in obj:
            source = clean(obj.get("title"))
        elif "human_review" in obj:
            item = clean(obj.get("title"))
    return source, item


FAMILY = """WITH RECURSIVE family(id) AS (
    SELECT ? UNION SELECT w.workflow_uuid FROM workflow_status w JOIN family f ON w.parent_workflow_id=f.id
    WHERE w.application_name='assistant' OR w.application_name IS NULL
    UNION SELECT o.child_workflow_id FROM operation_outputs o JOIN family f ON o.workflow_uuid=f.id
    JOIN workflow_status w ON w.workflow_uuid=o.child_workflow_id
    WHERE w.application_name='assistant' OR w.application_name IS NULL
)"""
OWNERS = ("JobWorkflows", "ProposalWorkflows", "ResearchWorkflows")
VERSIONS = ("", ".v2", ".v3")


def business_step_tree(db, workflow_id, steps):
    """Place shown checkpoints under their workflow and recorded invocation."""
    if not steps:
        return []
    rows = db.execute(f"""{FAMILY}
        SELECT w.workflow_uuid, w.name, w.attributes, w.parent_workflow_id, w.created_at,
               o.workflow_uuid AS caller, o.function_id AS invocation
        FROM family f JOIN workflow_status w ON w.workflow_uuid=f.id
        LEFT JOIN operation_outputs o ON o.child_workflow_id=w.workflow_uuid
             AND o.workflow_uuid!=w.workflow_uuid AND o.workflow_uuid IN (SELECT id FROM family)
        ORDER BY w.workflow_uuid, (o.workflow_uuid=w.parent_workflow_id) DESC,
                 (o.function_name='DBOS.getResult'), o.started_at_epoch_ms, o.workflow_uuid, o.function_id
        """, (workflow_id,))
    workflows = {}
    for row in rows:
        workflows.setdefault(row["workflow_uuid"], row)

    branches = defaultdict(list)
    checkpoints = {}
    for step in steps:
        owner, number = step["workflow"], step["number"]
        node = {"workflow": owner, "number": number, "children": []}
        checkpoints[owner, number] = node
        branches[owner].append(((number, 0, owner), node))

    groups = {workflow_id: {"children": []}}
    for owner, _ in checkpoints:
        lineage = set()
        while owner not in groups:
            row = workflows[owner]
            lineage.add(owner)
            parent, caller = row["parent_workflow_id"], row["caller"]
            # A reused workflow may have been created outside this execution.
            if parent == owner or parent not in workflows:
                parent = caller
            invocation = row["invocation"] if parent == caller else None
            if parent is None or parent in lineage:
                parent, invocation = workflow_id, None
            node = groups[owner] = {
                "workflow": owner,
                "title": label(row["name"], json.loads(row["attributes"] or "{}") or {}),
                "children": [],
            }
            if checkpoint := checkpoints.get((parent, invocation)):
                checkpoint["children"].append(node)
            else:
                order = invocation if invocation is not None else float("inf")
                branches[parent].append(((order, row["created_at"] or 0, owner), node))
            owner = parent

    for owner, children in branches.items():
        groups[owner]["children"] = [node for _, node in sorted(children, key=lambda child: child[0])]
    return groups[workflow_id]["children"]


def event(kind, title, details, workflow, number, time, url=None):
    return {"kind": kind, "title": title, "details": details, "workflow": workflow,
            "number": number, "time": time, "url": url}


def step_events(name, row, value, title, lines, error, stamp):
    workflow, number = row["workflow_uuid"], row["function_id"]
    if error:
        return [event("error", title, error, workflow, number, stamp)]
    obj = values(value)
    if name == "read_review":
        pairs = (("human_review", "审批"), ("human_instruction", "人工说明"),
                 ("result_review", "验收"), ("result_feedback", "验收反馈"))
        details = [f"{label}：{clean(obj[key])}" for key, label in pairs if clean(obj.get(key))]
        return [event("feedback", "读取人工反馈", details, workflow, number, stamp, saved_url(value))] if details else []
    if name in {"read_sources", "read_source", "read_brainstorm_context", "read_preferences", "read_interests",
                "read", "prepare_article", "organize_source", "read_project_context", "collect", "discover",
                "collect_tracking", "tracking_batch", "read_tracking_pool", "read_focused_ideas", "read_focused_topics",
                "search_focused_group", "search_focused_topic", "read_focused_evidence"}:
        kind = "evidence"
    elif name in {"commission_source", "draft", "select_action", "decide", "assess", "assess_brainstorm",
                  "extract", "request_input", "open_resolution", "resolve_source_change", "compose_task",
                  "plan_project_event", "collection_brief", "tracking_brief", "extract_tracking_topics", "rank_tracking",
                  "plan_focused_queries", "assess_focused_idea_paper", "assess_focused_paper"}:
        kind = "decision"
    elif name in {"close_item", "acknowledge", "accept_plan", "apply_reconciliation", "apply_resolution",
                  "finish_resolution"}:
        kind = "disposition"
    else:
        kind = "result"
    url = saved_url(value)
    if url and name in {"publish_artifact", "publish_manuscript", "publish_source_brief", "publish", "save_result"}:
        kind = "result_link"
    if lines or url:
        return [event(kind, title, lines, workflow, number, stamp, url)]
    if kind == "disposition":
        return [event(kind, title, [], workflow, number, stamp)]
    return []


def invocation_module(step, component):
    roles = {"illustrator": "Illustrator", "writer": "Writer", "curator": "Curator", "router": "Router", "proposer": "Proposer",
             "investigator": "Investigator", "planner": "Planner", "evidence": "Evidence Reader",
             "recommender": "Recommender", "pool_editor": "Pool Editor", "collector": "Collector", "experiment": "Codex 实验执行",
             "project_steward": "Project Steward"}
    role = roles.get((component or "").split(".", 1)[0])
    return role or STEPS.get(step, ("", component or step or "Agent"))[1]


def merge_calls(fresh, older):
    """Use independently captured attempts first, matching provider records from the same checkpoint."""
    if not older:
        return fresh
    duplicate = any(
        call["status"] == "success"
        and (call["provider"] or "").casefold() == (older["provider"] or "").casefold()
        and (not older["model"] or not call["model"] or call["model"] == older["model"])
        for call in fresh
    )
    return fresh if duplicate else [*fresh, older]


def report_contexts(rows):
    """Use neighboring durable steps only when their workflow links the facts."""
    contexts, idea_reads, planned, briefs = {}, {}, {}, {}
    watches, current_watch = {}, {}
    by_id = {(row["workflow_uuid"], row["function_id"]): row for row in rows}
    for (owner, number), row in sorted(by_id.items()):
        name = short_name(row["function_name"])
        context = contexts[owner, number] = {}
        if name in {"collection_brief", "tracking_brief"}:
            briefs[owner] = unpack(row["output"], row["serialization"])
            following = by_id.get((owner, number + 1))
            if following is not None and short_name(following["function_name"]) == "collect":
                context["following"] = unpack(following["output"], following["serialization"])
        if name in {"collect", "collect_tracking"}:
            context["brief"] = briefs.get(owner)
        if short_name(row["workflow_name"]) != "focused_papers":
            continue
        if name == "read_focused_ideas":
            result = unpack(row["output"], row["serialization"])
            if isinstance(result, (tuple, list)) and result and isinstance(result[0], (tuple, list)):
                idea_reads[owner] = (number, result[0])
                watches[owner] = iter(result[0])
        # Each watch starts with one batch check, including cache hits and failed searches.
        if name == "tracking_batch":
            watch = next(watches[owner], None) if owner in watches else None
            current_watch[owner] = values(watch).get("idea")
            briefs.pop(owner, None)
        if name in {"tracking_batch", "tracking_brief", "collect_tracking", "save_tracking_history"}:
            context["fallback_idea"] = current_watch.get(owner)
        if name == "plan_focused_queries":
            read_number, ideas = idea_reads.get(owner, (number, []))
            offset = number - read_number - 1
            if 0 <= offset < len(ideas):
                context["fallback_idea"] = values(ideas[offset]).get("idea")
            result = unpack(row["output"], row["serialization"])
            if isinstance(result, (tuple, list)) and len(result) >= 2 and isinstance(result[0], (tuple, list)):
                provenance = values(result[2]) if len(result) > 2 else {}
                idea = provenance.get("idea") or context.get("fallback_idea")
                if idea:
                    planned.setdefault(owner, []).append((idea, result[0]))
        if name == "search_focused_group":
            context["planned"] = planned.get(owner, [])
    return contexts


def activity(metadata, workflow_id):
    run = metadata.get(workflow_id)
    if not run:
        return None
    with closing(metadata.connect()) as db:
        row = db.execute("""SELECT w.serialization,coalesce(i.inputs,w.inputs) AS inputs,
            coalesce(o.output,w.output) AS output,coalesce(o.error,w.error) AS error FROM workflow_status w
            LEFT JOIN workflow_input i USING(workflow_uuid) LEFT JOIN workflow_output o USING(workflow_uuid)
            WHERE workflow_uuid=?""",(workflow_id,)).fetchone()
        # Follow child-workflow references as well as parent IDs. Reused durable
        # operations can be referenced by more than one dispatch.
        operations = [f"{owner}.{name}{suffix}" for owner in
                      ("JobWorkflows", "ProposalWorkflows", "ResearchWorkflows")
                      for name in STEPS for suffix in VERSIONS]
        marks = ",".join("?" for _ in operations)
        highlights = [f"ResearchWorkflows.{name}" for name in RECOMMENDATION_HIGHLIGHTS]
        priority_marks = ",".join("?" for _ in highlights)
        rows = db.execute(f"""{FAMILY}
          SELECT o.rowid AS cursor, o.*, w.name AS workflow_name
          FROM operation_outputs o JOIN family f ON f.id=o.workflow_uuid
          JOIN workflow_status w ON w.workflow_uuid=f.id
          WHERE o.function_name IN ({marks})
          ORDER BY (o.function_name NOT IN ({priority_marks})), o.started_at_epoch_ms, o.rowid LIMIT 121""",
                          [workflow_id, *operations, *highlights]).fetchall()
        calls_by_step = {}
        checkpoint_keys = set()
        if attach_invocations(db, metadata):
            captured = db.execute(f"""{FAMILY}
                SELECT {RECORDED_COLUMNS}, w.status AS workflow_status, o.function_name AS checkpoint_name
                FROM model_history.invocations i JOIN family f ON f.id=i.workflow
                JOIN workflow_status w ON w.workflow_uuid=i.workflow
                LEFT JOIN operation_outputs o ON o.workflow_uuid=i.workflow AND o.function_id=i.number
                ORDER BY i.time DESC, i.id DESC LIMIT 361""", (workflow_id,)).fetchall()
            for captured_row in reversed(captured[:360]):
                call = summarize_recorded(captured_row)
                key = (call["workflow"], call["number"])
                if captured_row["checkpoint_name"] is not None:
                    checkpoint_keys.add(key)
                calls_by_step.setdefault(key, []).append(call)
        else:
            captured = []
        steps = []
        titles = {}
        contexts = report_contexts(rows)
        for stored in rows[:120]:
            step = business_step(stored, report_context=contexts[stored["workflow_uuid"], stored["function_id"]])
            owner = step["workflow"] = stored["workflow_uuid"]
            name = short_name(stored["function_name"])
            if (name in {"collect", "save_report", "collection_brief", "save_directions"}
                    and stored["completed_at_epoch_ms"] and stored["completed_at_epoch_ms"] < run["created_at"]):
                step["subject"] = "复用历史记录" + (" · " + step["subject"] if step["subject"] else "")
            source_step = name in {"organize_source", "commission_source", "publish_manuscript", "brief_source", "publish_source_brief", "acknowledge", "read_source"}
            if stored["workflow_name"].startswith("ProposalWorkflows.") and (source_step or not step["subject"]):
                if owner not in titles:
                    titles[owner] = item_titles(db, owner)
                source, item = titles[owner]
                if source_step:
                    step["subject"] = source or step["subject"]
                else:
                    step["subject"] = item or source
            key = (owner, step["number"])
            fresh = calls_by_step.pop(key, [])
            step["calls"] = merge_calls(fresh, historical_summary(stored, step))
            steps.append(step)
        # A live or interrupted invocation may have started before DBOS could
        # save a checkpoint. The observed call supplies its own timeline anchor.
        for (owner, number), fresh in calls_by_step.items():
            if (owner, number) in checkpoint_keys:
                stored = db.execute("""SELECT rowid AS cursor, * FROM operation_outputs
                    WHERE workflow_uuid=? AND function_id=?""", (owner, number)).fetchone()
                if stored["function_name"] in operations:
                    continue
                # A provider outside the hand-labelled actions can still be
                # inspected without treating its checkpoint as absent.
                checkpoint = "error" if stored["error"] else "saved"
                output = describe(unpack(stored["output"], stored["serialization"]))
                errors = describe_error(stored["error"], stored["serialization"])
            else:
                checkpoint, output, errors = None, [], []
            step_name = fresh[0]["step"]
            title, module = STEPS.get(step_name, (step_name or "调用 Agent", fresh[0]["module"]))
            if owner not in titles:
                titles[owner] = item_titles(db, owner)
            source, item = titles[owner]
            work = build_report(step_name, None, output, errors, checkpoint=checkpoint)[1] if checkpoint else {
                "summary": "正在执行，尚未保存工作结果。" if fresh[-1]["status"] == "running"
                           else "目前仅有 Agent 调用记录。", "sections": []}
            steps.append({"workflow": owner, "number": number, "action": title, "module": module,
                          "subject": item or source, "time": fresh[0]["time"], "checkpoint": checkpoint,
                          "calls": fresh, "call": None, "result": output, "error": errors, "events": [], "report": work})
        more_steps = len(rows) > 120 or len(captured) > 360 or len(steps) > 120
        # Retain both collections and editions even when reading produces more than 120 steps.
        labels = {STEPS[name][0] for name in RECOMMENDATION_HIGHLIGHTS}
        steps.sort(key=lambda step: (step["action"] not in labels, step["time"] or 0, step["number"]))
        steps = sorted(steps[:120], key=lambda step: (step["time"] or 0, step["number"]))
        step_tree = business_step_tree(db, workflow_id, steps)
    args = workflow_args(row["inputs"], row["serialization"])
    subject = next((clean(values(a).get("title")) for a in args if clean(values(a).get("title"))), "")
    if not subject and all(step["workflow"] == workflow_id for step in steps):
        subject = next((step["subject"] for step in steps if step["subject"]), "")
    if short_name(run["name"]) == "dispatch" and args and isinstance(args[0], str):
        run["title"] = JOB_LABELS.get(args[0], run["title"])
    errors = describe_error(row["error"], row["serialization"])
    if run["status"] == "ERROR":
        failed = next((step for step in reversed(steps) if step["error"]), None)
        if failed:
            reason = f"{failed['module']} · {failed['action']}：{'；'.join(failed['error'])}"
            errors = [reason, *(line for line in errors if line not in failed["error"])]
    refs = metadata.references(workflow_id)
    inputs = [line for a in args for line in describe(a)]
    result = describe(unpack(row["output"], row["serialization"]))
    events = [entry for step in steps for entry in step.pop("events")]
    if inputs:
        events.insert(0, event("input", "任务输入", inputs, workflow_id, None, run["started_at"]))
    if result:
        events.append(event("result", "已保存的任务结果", result, workflow_id, None, run["completed_at"]))
    if errors and not any(entry["kind"] == "error" for entry in events):
        events.append(event("error", "已保存的任务错误", errors, workflow_id, None, run["completed_at"]))
    return {"run": run, "subject": subject, "more_steps": more_steps, "input": inputs,
            "result": result, "error": errors, "steps": steps, "step_tree": step_tree, "events": events,
            "parents": refs["parents"], "children": refs["children"]}


def trace_names():
    return [f"{prefix}.{step}{suffix}" for prefix in ("JobWorkflows","ProposalWorkflows","ResearchWorkflows")
             for step in TRACE_FIELDS for suffix in VERSIONS]


class UsageTotals:
    """Reuse measurements from immutable checkpoints and discard deleted records."""

    def __init__(self):
        self.rows = {}
        self.lock = Lock()

    def read(self, metadata):
        names = trace_names() + ["ProposalWorkflows.read_review", "ProposalWorkflows.publish_artifact"]
        marks = ",".join("?" for _ in names)
        current = {}
        with self.lock, closing(metadata.connect()) as db:
            db.execute("BEGIN")
            records = db.execute(f"""SELECT o.rowid, o.workflow_uuid, o.function_id, o.completed_at_epoch_ms,
                    o.function_name, o.started_at_epoch_ms FROM operation_outputs o JOIN workflow_status w USING(workflow_uuid)
                WHERE (w.application_name='assistant' OR w.application_name IS NULL)
                AND o.function_name IN ({marks}) AND o.output IS NOT NULL""", names)
            for row in records:
                key = tuple(row)
                if key in self.rows:
                    current[key] = self.rows[key]
                    continue
                payload = db.execute("SELECT output,serialization FROM operation_outputs WHERE rowid=?", (row[0],)).fetchone()
                obj = values(unpack(*payload))
                step = short_name(row["function_name"])
                metric = None
                if step == "read_review":
                    reviewed = obj.get("human_review") in {"Approved", "Resolve", "Rejected", "Revision Requested", "Submit External Result"}
                    accepted = obj.get("result_review") in {"Qualified", "Unqualified"}
                    if obj.get("page_id") and (reviewed or accepted):
                        metric = ("review", obj["page_id"])
                elif step == "publish_artifact":
                    if obj.get("key") and obj.get("url"):
                        metric = ("artifact", obj["key"])
                else:
                    call = call_data(step, obj, "")
                    if call:
                        start = row["started_at_epoch_ms"]
                        end = row["completed_at_epoch_ms"]
                        elapsed = end - start if start and end and end >= start else None
                        metric = ("usage", call["tokens_in"], call["tokens_out"], call["cached"],
                                  call["model"] or "未记录模型", (start or end or 0) // 3600000, elapsed, calling_module(step, obj))
                current[key] = metric
            self.rows = current
        metrics = [m for m in current.values() if m]
        calls = [m for m in metrics if m[0] == "usage"]
        measured = [m for m in calls if isinstance(m[1], int) and isinstance(m[2], int)]
        cache = [m for m in measured if isinstance(m[3], int) and 0 <= m[3] <= m[1]]
        # Return compact hourly aggregates. Only the original producing step owns usage.
        buckets = {}
        for _, inputs, outputs, cached, model, hour, elapsed, caller in calls:
            bucket = buckets.setdefault((hour, model, caller), dict(hour=hour, model=model, caller=caller, calls=0, measured=0,
                inputs=0, outputs=0, cached=0, cache_inputs=0, cache_samples=0, elapsed=0, timed=0))
            bucket["calls"] += 1
            if elapsed is not None:
                bucket["timed"] += 1
                bucket["elapsed"] += elapsed
            if isinstance(inputs, int) and isinstance(outputs, int):
                bucket["measured"] += 1
                bucket["inputs"] += inputs
                bucket["outputs"] += outputs
                if isinstance(cached, int) and 0 <= cached <= inputs:
                    bucket["cache_samples"] += 1
                    bucket["cache_inputs"] += inputs
                    bucket["cached"] += cached
        return {"series": list(buckets.values()), "calls": len(calls), "measured": len(measured),
                "input": sum(m[1] for m in measured), "output": sum(m[2] for m in measured),
                "cache_samples": len(cache), "cache_input": sum(m[1] for m in cache),
                "cached": sum(m[3] for m in cache),
                "reviewed": len({m[1] for m in metrics if m[0] == "review"}),
                "artifacts": len({m[1] for m in metrics if m[0] == "artifact"})}


HISTORICAL_TIME = "COALESCE(o.started_at_epoch_ms,o.completed_at_epoch_ms,0)"
HISTORICAL_ID = "printf('h-%019d',o.rowid)"
APP_WORKFLOW = "(w.application_name='assistant' OR w.application_name IS NULL)"
PAGE_SIZE = 40
HISTORY_SCAN = 160


def summarize_recorded(row):
    return recorded_summary(row, invocation_module(row["step"], row["component"]))


def historical_summary(row, step):
    call = step["call"]
    if not call:
        return None
    start, end = row["started_at_epoch_ms"], row["completed_at_epoch_ms"]
    return {**call, "id": f"h-{row['cursor']:019d}", "workflow": row["workflow_uuid"], "number": row["function_id"],
            "time": start or end or 0, "ended_at": end,
            "duration_ms": end - start if start is not None and end is not None and end >= start else None,
            "status": "error" if step["error"] else "success", "source": "checkpoint",
            "step": short_name(row["function_name"]), "attempt": None}


def _old_calls(db, before_time, before_id):
    names = trace_names()
    marks = ",".join("?" for _ in names)
    rows = db.execute(f"""SELECT o.rowid AS cursor, o.*, w.name, w.attributes
        FROM operation_outputs o JOIN workflow_status w USING(workflow_uuid)
        WHERE {APP_WORKFLOW} AND o.function_name IN ({marks}) AND o.output IS NOT NULL
        AND ({HISTORICAL_TIME},{HISTORICAL_ID}) < (?,?)
        ORDER BY {HISTORICAL_TIME} DESC, o.rowid DESC LIMIT ?""",
        [*names, before_time, before_id, HISTORY_SCAN + 1]).fetchall()
    return rows[:HISTORY_SCAN], len(rows) > HISTORY_SCAN


def _recorded_for_step(db, workflow, number):
    return [summarize_recorded(row) for row in db.execute(f"""
        SELECT {RECORDED_COLUMNS}, w.status AS workflow_status
        FROM model_history.invocations i JOIN workflow_status w ON w.workflow_uuid=i.workflow
        WHERE i.workflow=? AND i.number=? ORDER BY i.time DESC LIMIT 40""", (workflow, number))]


def _call_row(db, summary, row, step=None):
    task = (step or {}).get("subject") or clean((json.loads(row["attributes"] or "{}") or {}).get("title"))
    if not task:
        source, item = item_titles(db, summary["workflow"])
        task = item or source
    if not task:
        context = db.execute("""SELECT serialization,output FROM operation_outputs
            WHERE workflow_uuid=? AND function_id<=? AND function_name IN
            ('ProposalWorkflows.read_review','ProposalWorkflows.organize_source','ProposalWorkflows.draft')
            ORDER BY function_id DESC LIMIT 1""", (summary["workflow"], summary["number"])).fetchone()
        if context:
            task = clean(values(unpack(context["output"], context["serialization"])).get("title"))
    action, _ = STEPS.get(summary["step"], (summary["step"] or "调用 Agent", "Agent"))
    return {**summary, "task": task or label(row["name"], {}), "action": action,
            "subject": task or "", "result": [], "error": [], "call": summary}


def calls_page(metadata, before_time, before_id):
    """Page by observed start time with a stable tie-breaker for concurrent records."""
    with closing(metadata.connect()) as db:
        have_recorded = attach_invocations(db, metadata)
        fresh = []
        if have_recorded:
            rows = db.execute(f"""SELECT {RECORDED_COLUMNS}, w.status AS workflow_status, w.name, w.attributes
                FROM model_history.invocations i JOIN workflow_status w ON w.workflow_uuid=i.workflow
                WHERE {APP_WORKFLOW} AND (i.time,i.id)<(?,?) ORDER BY i.time DESC, i.id DESC LIMIT ?""",
                (before_time, before_id, PAGE_SIZE + 1)).fetchall()
            fresh = [_call_row(db, summarize_recorded(row), row) for row in rows]
        old = []
        rows, more_history = _old_calls(db, before_time, before_id)
        for row in rows:
            step = business_step(row)
            summary = historical_summary(row, step)
            if not summary:
                continue
            if have_recorded and summary not in merge_calls(_recorded_for_step(db, summary["workflow"], summary["number"]), summary):
                continue
            old.append(_call_row(db, summary, row, step))
        # Stop at the oldest inspected history row if additional checkpoints
        # might belong before the remaining recorded rows.
        floor = (0, "")
        if more_history:
            last = rows[-1]
            floor = (last["started_at_epoch_ms"] or last["completed_at_epoch_ms"] or 0, f"h-{last['cursor']:019d}")
        key = lambda entry: (entry["time"], entry["id"])
        combined = sorted((entry for entry in [*fresh, *old] if key(entry) >= floor), key=key, reverse=True)
        page = combined[:PAGE_SIZE]
        cursor = key(page[-1]) if len(combined) > PAGE_SIZE else floor if more_history else None
        return {"calls": page, "next": f"{cursor[0]}:{cursor[1]}" if cursor else None}


def _historical_turns(events):
    """Read only well-defined fields from previously stored model/CLI events."""
    turns, turn, tools = [], None, {}
    for entry in events:
        if not isinstance(entry, dict):
            continue
        if len(turns) >= 24:
            break
        if entry.get("kind") == "request" or entry.get("type") == "turn.started":
            prompt = []
            for part in event_parts(entry):
                kind = part.get("part_kind")
                if kind in {"user-prompt", "system-prompt", "tool-return", "retry-prompt"}:
                    prompt.append({"kind": kind, "content": part.get("content")})
                if kind in {"tool-return", "retry-prompt"} and part.get("tool_call_id") in tools:
                    tools[part["tool_call_id"]].update(result=part.get("content"), status=kind)
            turn = {"number": len(turns) + 1, "input": prompt or None, "instructions": entry.get("instructions"),
                    "tool_calls": [], "output": []}
            turns.append(turn)
            continue
        event_type = entry.get("type")
        if entry.get("kind") != "response" and event_type not in {"item.completed", "turn.completed", "turn.failed"}:
            continue
        if event_type == "item.completed" and values(entry.get("item")).get("type") not in {
            "agent_message", "web_search", "mcp_tool_call", "command_execution"
        }:
            continue
        if turn is None:
            turn = {"number": len(turns) + 1, "tool_calls": [], "output": []}
            turns.append(turn)
        for part in event_parts(entry):
            kind = part.get("part_kind")
            if kind == "text":
                turn["output"].append({"kind": kind, "content": part.get("content")})
            elif kind in {"tool-call", "native-tool-call", "builtin-tool-call"}:
                call = {"name": part.get("tool_name"), "kind": kind,
                        "id": part.get("tool_call_id"), "arguments": part.get("args")}
                turn["tool_calls"].append(call)
                tools[call["id"]] = call
            elif kind in {"native-tool-return", "builtin-tool-return"} and part.get("tool_call_id") in tools:
                tools[part["tool_call_id"]].update(result=part.get("content"), status=part.get("outcome"))
        if entry.get("type") == "item.completed":
            item = values(entry.get("item"))
            kind = item.get("type")
            if kind == "agent_message":
                turn["output"].append(item.get("text"))
            elif kind in {"web_search", "mcp_tool_call", "command_execution"}:
                call = {
                    "name": item.get("tool") or kind, "id": item.get("id"), "kind": kind,
                    "arguments": item.get("arguments", item.get("action", item.get("query", item.get("command")))),
                    "result": item.get("result", item.get("aggregated_output", item.get("error"))),
                    "status": item.get("status", item.get("exit_code")),
                }
                if kind == "web_search":
                    call.update(query=item.get("query"), error=item.get("error"), executed=True)
                    if isinstance(item.get("sources"), list):
                        call["sources"] = source_links(item["sources"])
                turn["tool_calls"].append(call)
        if entry.get("usage"):
            turn["usage"] = entry["usage"]
        if event_type == "turn.failed" and entry.get("error"):
            turn["error"] = entry["error"]
    return turns


def _checkpoint_detail(row):
    if row is None:
        return {"checkpoint_result": None, "checkpoint_error": None, "checkpoint": None, "checkpoint_time": None}
    encoding = row["serialization"]
    result = unpack(row["output"], encoding)
    return {"checkpoint_result": safe_payload(result), "checkpoint_error": describe_error(row["error"], encoding) or None,
            "checkpoint": "error" if row["error"] else "saved", "checkpoint_time": row["completed_at_epoch_ms"]}


def call_detail(metadata, call_id):
    """Fetch one invocation and the matching durable step result when available."""
    with closing(metadata.connect()) as db:
        if call_id.startswith("i-"):
            if not attach_invocations(db, metadata):
                return None
            row = db.execute(f"""SELECT {RECORDED_COLUMNS}, i.detail, w.status AS workflow_status, w.name,w.attributes
              FROM model_history.invocations i JOIN workflow_status w ON w.workflow_uuid=i.workflow
              WHERE {APP_WORKFLOW} AND i.id=?""", (call_id,)).fetchone()
            if row is None:
                return None
            summary = _call_row(db, summarize_recorded(row), row)
            step = db.execute("SELECT output,error,serialization,completed_at_epoch_ms FROM operation_outputs WHERE workflow_uuid=? AND function_id=?",
                              (row["workflow"], row["number"])).fetchone()
            capture = dict.fromkeys(("input", "instructions", "tools_available", "model_output", "result", "error"))
            capture.update(json.loads(row["detail"]))
            if "web_searches" not in capture:
                capture["web_searches"] = web_searches(capture.get("turns", []))
            # A later attempt can produce the durable output for this step.
            # Keep that result attached only to a recorded successful invocation.
            if summary["status"] != "success" and step is not None and step["error"] is None:
                step = None
            return {**summary, **_checkpoint_detail(step), **capture}
        row = db.execute(f"""SELECT o.rowid AS cursor,o.*,w.name,w.attributes FROM operation_outputs o
            JOIN workflow_status w USING(workflow_uuid) WHERE {APP_WORKFLOW} AND o.rowid=?""",
            (int(call_id[2:]),)).fetchone()
        if row is None:
            return None
        step = business_step(row)
        summary = historical_summary(row, step) if step else None
        if summary is None:
            return None
        process = saved_process(summary["step"], values(unpack(row["output"], row["serialization"])))
        events = process.get("events") or []
        turns = _historical_turns(events[:240])
        first = turns[0] if turns else {}
        last = turns[-1] if turns else {}
        capture = {"web_searches": web_searches(turns), "input": first.get("input"),
                   "instructions": first.get("instructions"), "tools_available": None,
                   "model_output": last.get("output") or None, "result": None,
                   "error": step["error"] or None, "turns": turns}
        bounded = BoundedPayload()
        captured = bounded.clean(capture)
        coverage = {key: "checkpoint" if capture.get(key) else "unknown"
                    for key in ("input", "instructions", "tools_available", "model_output", "result")}
        return {**_call_row(db, summary, row, step), **_checkpoint_detail(row), **captured,
                "coverage": coverage, "truncated": bounded.truncated or len(events) > 240 or len(turns) >= 24}
