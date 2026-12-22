"""Show recent research outcomes and pending decisions from local saved state."""

from collections import Counter
from contextlib import closing
from uuid import UUID

from .activity import clean, describe_error, item_titles, saved_url, short_name, unpack, values
from .metadata import RunFilters
from .step_reports import MODES, timed_out

_STAGES = (
    "ProposalWorkflows.read_review", "ProposalWorkflows.publish_proposal",
    "ProposalWorkflows.save_result", "ProposalWorkflows.open_resolution",
    "ProposalWorkflows.publish_manuscript", "ProposalWorkflows.publish_source_brief",
    "ProposalWorkflows.publish_artifact",
)


def _brief(text, limit=100):
    line = " ".join(clean(text).split())
    return line[:limit] + "…" if len(line) > limit else line


def _decision(state, obj):
    """Order by what a decision unlocks, independent of title wording."""
    proposal = values(obj.get("proposal"))
    result = values(obj.get("result"))
    scope = proposal.get("review_scope") or proposal.get("action")
    reason = proposal.get("review_text") or proposal.get("reason") or proposal.get("purpose")
    questions = result.get("questions") or proposal.get("questions") or []
    if state == "Needs Resolution":
        priority, label = 1, "裁决来源变更"
        # Resolution questions and reason are executor instructions, not review copy.
        decision = proposal.get("review_scope") or obj.get("resolution_question") or "决定如何处理来源变更前已完成的工作。"
        reason = proposal.get("review_text")
    elif state == "Needs Input" or (state == "Open" and proposal.get("kind") == "clarification"):
        priority, label = 1, "补充信息"
        decision = next(iter(questions), None) or "补充缺失信息，供助手重新拟议任务。"
    elif state == "Executed":
        priority, label = 2, "验收成果"
        decision = proposal.get("expected_result") or "确认成果是否合格，或指出需要修订的内容。"
        reason = values(result.get("manuscript")).get("summary") or result.get("content")
    elif proposal.get("kind") == "retention":
        priority, label = 4, "决定是否留存"
        decision = scope or "决定是否保留这条研究线索。"
    else:
        priority, label = 3, "审批任务"
        decision = scope or proposal.get("expected_result") or "确认拟议工作是否值得开展，或提出修订意见。"
    detail = _brief(reason)
    return {"priority": priority, "link_label": label + " ↗", "decision": _brief(decision, 140),
            "reason": detail if detail != _brief(decision) else ""}


def _daily_result(db):
    """Use the latest edition checkpoint, including partial results before a failed run."""
    run = db.execute("""SELECT workflow_uuid, status, updated_at FROM workflow_status
        WHERE name='ResearchWorkflows.recommendations'
          AND (application_name='assistant' OR application_name IS NULL)
        ORDER BY created_at DESC LIMIT 1""").fetchone()
    if not run:
        return
    workflow = run["workflow_uuid"]
    row = db.execute("""SELECT output, serialization FROM operation_outputs
        WHERE workflow_uuid=? AND function_name='ResearchWorkflows.save_report'
        ORDER BY function_id DESC LIMIT 1""", (workflow,)).fetchone()
    report = values(unpack(*row)) if row else {}
    if report.get("demo"):
        return
    if {"published_count", "reading_attempts", "target_count"} <= report.keys():
        published = report["published_count"]
        progress = f"读过 {report['reading_attempts']} 项 · 已发布 {published} 项"
        if "selection_limit" in report:
            progress += f" · 期望约 {report['target_count']} 项"
        elif published < report["target_count"]:
            progress += f" · 目标 {report['target_count']} 项"
    else:
        count = sum(bool(saved_url(unpack(raw, encoding))) for raw, encoding in db.execute(
            """SELECT output, serialization FROM operation_outputs WHERE workflow_uuid=?
               AND function_name='ResearchWorkflows.publish' AND output IS NOT NULL AND error IS NULL""", (workflow,)
        ))
        status = {"SUCCESS": "未保存汇总", "PENDING": "仍在执行", "CANCELLED": "已取消"}.get(run["status"], "未完成")
        progress = f"{status} · 已确认发布 {count} 项"
    limitations = _limitations(report)
    return {"kind": "result", "workflow": workflow, "time": run["updated_at"], "title": "每日推荐",
            "reason": progress, "limitations": limitations,
            "links": [{"title": _brief(values(entry).get("title")), "url": saved_url(entry)}
                      for column in report.get("edition_columns", {}).values()
                      for entry in column.get("published", []) if saved_url(entry)]}


def _limitations(report):
    """Distinguish incomplete searches from reading or writing limitations."""
    affected = set()
    for column in report.get("edition_columns", {}).values():
        for phase in ("initial", "refill"):
            for failure in (column.get(phase) or {}).get("failures", []):
                channel = failure.partition(":")[0]
                if channel in {"AMiner", "arXiv", "Codex web"}:
                    affected.add(channel)
    issues = set()
    if report.get("shortfall_reason"):
        issues.add(report["shortfall_reason"].rstrip("。"))
    for key, reason in report.get("source_failures", {}).items():
        parts = key.removeprefix("refill:").split(":")
        if parts[0] in {"collector", "discovery"}:
            issues.add("采集超时，检索未完成" if timed_out(reason) else "检索覆盖受限")
        elif parts[0] in {"arxiv", "aminer"} and len(parts) == 2 and parts[1].isdigit():
            affected.add({"arxiv": "arXiv", "aminer": "AMiner"}[parts[0]])
        elif parts[0] == "ranking":
            issues.add("候选排序受限")
        else:
            issues.add("部分材料阅读或成稿受限")
    if affected:
        issues.discard("检索覆盖受限")
        issues.add("、".join(sorted(affected)) + " 部分检索受限")
    if report.get("pending_count"):
        issues.add(f"{report['pending_count']} 项待恢复")
    return " · ".join(sorted(issues))


def _focused_result(db):
    row = db.execute("""SELECT o.workflow_uuid, o.output, o.serialization, o.completed_at_epoch_ms
        FROM operation_outputs o JOIN workflow_status w USING(workflow_uuid)
        WHERE o.function_name='ResearchWorkflows.save_focused_papers'
          AND (w.application_name='assistant' OR w.application_name IS NULL)
        ORDER BY o.completed_at_epoch_ms DESC LIMIT 1""").fetchone()
    if not row:
        return
    edition = values(values(unpack(row["output"], row["serialization"])).get("edition"))
    if not edition:
        return
    counts = Counter()
    for raw, encoding in db.execute("""SELECT output, serialization FROM operation_outputs
            WHERE workflow_uuid=? AND function_name='ResearchWorkflows.search_focused_group'""",
                                    (row["workflow_uuid"],)):
        result = unpack(raw, encoding)
        if isinstance(result, (list, tuple)) and len(result) > 2:
            info = values(result[2])
            status = info.get("reason") if info.get("status") == "skipped" else info.get("status")
            counts[info.get("source"), status] += 1
    limits = []
    if "collector" in edition.get("failures", []):
        for raw, encoding in db.execute("""SELECT output, serialization FROM operation_outputs
                WHERE workflow_uuid=? AND function_name IN
                ('ResearchWorkflows.collect_tracking', 'ResearchWorkflows.tracking_batch')""", (row["workflow_uuid"],)):
            failures = values(unpack(raw, encoding)).get("failures", {})
            if any(timed_out(reason) for reason in failures.values()):
                limits.append("主线采集超时，检索未完成")
                break
        else:
            limits.append("主线采集受限")
    for key, name in (("aminer", "AMiner"), ("arxiv", "arXiv")):
        failed = counts[key, "failed"]
        if failed:
            limits.append(f"{name} {failed}/{failed + counts[key, 'completed']} 组检索失败")
        elif counts[key, "unconfigured"]:
            limits.append(f"{name} 未配置")
        elif key in edition.get("failures", []):
            limits.append(f"{name} 检索受限")
    if "writing" in edition.get("failures", []):
        limits.append("部分短文未能成稿")
    if "evidence" in edition.get("failures", []):
        limits.append("部分论文缺少可核实的一手材料")
    if set(edition.get("failures", [])) - {"aminer", "arxiv", "writing", "evidence", "collector"}:
        limits.append("部分步骤未完成")
    for stage, label in (("sync_focused_dashboard", "Notion 简报"), ("sync_focused_research_feed", "简报归档")):
        saved = db.execute("""SELECT o.output, o.serialization FROM operation_outputs o
            JOIN workflow_status w USING(workflow_uuid)
            WHERE o.function_name=? AND o.completed_at_epoch_ms>=?
              AND (w.application_name='assistant' OR w.application_name IS NULL)
            ORDER BY o.completed_at_epoch_ms DESC LIMIT 1""",
                           (f"ResearchWorkflows.{stage}", row["completed_at_epoch_ms"])).fetchone()
        sync = values(unpack(*saved)) if saved else {}
        if sync.get("status") == "unverified" and sync.get("day", edition.get("day")) == edition.get("day"):
            limits.append(f"{label}未确认")
    status = {"no_topics": "没有符合条件的 Idea", "no_matches": "检索完成，暂无合适论文",
              "unavailable": "本期研究短文未能完成"}.get(edition.get("status"), f"本地已保存 {len(edition.get('papers', []))} 篇")
    if mode := MODES.get(edition.get("mode")):
        status = f"{mode}追踪 · {status}"
    return {"kind": "result", "workflow": row["workflow_uuid"], "time": row["completed_at_epoch_ms"],
            "title": "Idea 论文简报", "reason": status, "limitations": " · ".join(limits)}


_RESULT_REASONS = {
    "save_result": "已保存执行结果",
    "publish_manuscript": "已归档成稿",
    "publish_source_brief": "已归档材料摘要",
    "publish_artifact": "已归档保留成果",
}


def _saved_item(db, owner, page):
    """Read the indexed proposal even before the first review or after older steps roll off."""
    row = db.execute("""SELECT e.value, e.serialization FROM workflow_events e
        JOIN workflow_status w USING(workflow_uuid)
        WHERE e.workflow_uuid=? AND e.key='state'
          AND (w.application_name='assistant' OR w.application_name IS NULL)""", (owner,)).fetchone()
    state = values(unpack(*row)) if row else {}
    item = values(state.get("item"))
    if item.get("page_id") != page:
        return {}
    # Older cards predate Writer copy. Ask about the work actually retained.
    pending = values(state.get("pending_work"))
    if pending.get("needs_destination"):
        return {**item, "resolution_question": "保留的稿件应存放在哪里？"}
    if pending.get("result"):
        return {**item, "resolution_question": "来源已变更，已有成果是否仍符合当前要求？"}
    if pending.get("work"):
        return {**item, "resolution_question": "来源已变更，是否继续归档保留的稿件？"}
    return item


def research_overview(metadata):
    """Summarize verified local pointers and checkpoints without calling Notion."""
    actions, results, issues = [], [], []
    index = metadata.directory / "index.sqlite"
    active = []
    if index.is_file():
        with closing(metadata.connect(index)) as db:
            active = db.execute("""SELECT work.*, r.title FROM work LEFT JOIN resolution_titles r USING(page_id)
                 WHERE status IN ('Open','Needs Input','Needs Resolution','Executed')
                 ORDER BY work.rowid DESC LIMIT 80""").fetchall()
    snapshots = {}
    resolution_links = {}
    links = set()
    active_ids = {row["page_id"] for row in active}
    with closing(metadata.connect()) as db:
        results.extend(result for result in (_daily_result(db), _focused_result(db)) if result)
        marks = ",".join("?" for _ in _STAGES)
        rows = db.execute(f"""SELECT o.*, w.name, w.attributes
           FROM operation_outputs o JOIN workflow_status w USING(workflow_uuid)
           WHERE o.function_name IN ({marks}) AND o.output IS NOT NULL
             AND (w.application_name='assistant' OR w.application_name IS NULL)
           ORDER BY o.completed_at_epoch_ms DESC, o.rowid DESC LIMIT 120""", _STAGES)
        titles = {}
        for row in rows:
            workflow = row["workflow_uuid"]
            at = row["completed_at_epoch_ms"] or row["started_at_epoch_ms"]
            value = unpack(row["output"], row["serialization"])
            obj = values(value)
            stage = short_name(row["function_name"])
            url = saved_url(value)
            if stage == "open_resolution" and url:
                resolution_links.setdefault(workflow, {"url": url, "time": at})
            page = obj.get("page_id")
            if page in active_ids and clean(obj.get("title")):
                snapshots.setdefault(page, (obj, workflow, at, url))
            if stage not in _RESULT_REASONS or not url or url in links or len(results) >= 8:
                continue
            title = clean(obj.get("title"))
            if not title:
                if workflow not in titles:
                    titles[workflow] = item_titles(db, workflow)
                source, item = titles[workflow]
                title = item or source
            if title:
                results.append({"kind": "result", "title": title, "reason": _RESULT_REASONS[stage], "time": at,
                                "url": url, "workflow": workflow, "page_id": page})
                links.add(url)
        for record in active:
            page, owner = record["page_id"], record["workflow_id"]
            obj, workflow, at, url = snapshots.get(page, ({}, owner, None, None))
            state = record["status"]
            if not obj or state == "Needs Resolution":
                # open_resolution returns only a URL. The owner retains the Writer's
                # title and scope even if a subsequent review omitted the proposal.
                saved = _saved_item(db, owner, page)
                if saved:
                    proposal = {**values(obj.get("proposal")), **values(saved.get("proposal"))}
                    obj = {**saved, **obj, "proposal": proposal}
                    url = url or saved_url(saved)
            if state == "Open" and obj.get("human_review") in {
                "Approved", "Rejected", "Resolve", "Revision Requested", "Submit External Result"
            }:
                continue
            if state == "Executed" and obj.get("result_review") in {"Qualified", "Unqualified"}:
                continue
            run = metadata.get(workflow)
            if not run:
                continue
            resolution = resolution_links.get(owner, {}) if state == "Needs Resolution" else {}
            title = (clean(values(obj.get("proposal")).get("review_title")) or clean(record["title"])
                     or clean(obj.get("title")) or clean(run["attributes"].get("title")))
            if not title:
                continue
            url = url or resolution.get("url")
            if not url:
                try:
                    url = f"https://www.notion.so/{UUID(page).hex}"
                except (ValueError, AttributeError):
                    pass
            actions.append({"kind": "action", "title": title, **_decision(state, obj),
                            "time": at or resolution.get("time") or run["updated_at"],
                            "url": url, "workflow": workflow, "page_id": page})
        errors = metadata.list_runs(RunFilters(since="7d", scope="all", status="FAILED", page_size=24))["items"]
        parents = {run.get("parent_id") for run in errors}
        for run in errors:
            workflow = run["id"]
            if workflow in parents or run["name"] in {"scheduled_job", "recover_requested_workflow", "JobWorkflows.dispatch"}:
                continue
            row = db.execute("""SELECT error, serialization FROM operation_outputs
                WHERE workflow_uuid=? AND error IS NOT NULL
                ORDER BY function_id DESC LIMIT 1""", (workflow,)).fetchone()
            reason = describe_error(row["error"], row["serialization"]) if row else []
            source, item = item_titles(db, workflow)
            title = item or source or clean(run["title"])
            message = _brief(reason[0], 140) if reason else "执行出错"
            if message.startswith("Token request to https://auth.openai.com"):
                message = "ChatGPT 授权刷新失败" + ("（HTTP 401）" if "401" in message else "")
            previous = next((entry for entry in issues if entry["title"] == title and entry["reason"] == message), None)
            if previous:
                previous["count"] += 1
                continue
            issues.append({"kind": "issue", "title": title, "count": 1,
                           "reason": message, "time": run["updated_at"],
                           "url": None, "workflow": workflow})
    actions.sort(key=lambda item: (item["priority"], -(item["time"] or 0)))
    items = [*actions, *results, *issues[:8]]
    return {"as_of": max((item["time"] for item in items if item["time"] is not None), default=None),
            "items": items}
