"""Show recent research outcomes and pending decisions from local saved state."""

from contextlib import closing

from uuid import UUID

from .activity import clean, describe_error, item_titles, saved_url, short_name, unpack, values
from .metadata import RunFilters

_ACTION_REASONS = {
    "Open": "等待审批",
    "Needs Input": "等待补充信息",
    "Needs Resolution": "等待裁决",
    "Executed": "等待验收",
}
_STAGES = (
    "ProposalWorkflows.read_review", "ProposalWorkflows.publish_proposal",
    "ProposalWorkflows.save_result", "ProposalWorkflows.open_resolution",
    "ProposalWorkflows.publish_manuscript", "ProposalWorkflows.publish_source_brief",
    "ProposalWorkflows.publish_artifact", "ResearchWorkflows.publish",
)
_RESULT_REASONS = {
    "save_result": "已保存执行结果",
    "publish_manuscript": "已归档成稿",
    "publish_source_brief": "已归档材料摘要",
    "publish_artifact": "已归档保留成果",
    "publish": "已发布研究推荐",
}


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
            if state == "Open" and obj.get("human_review") in {
                "Approved", "Rejected", "Resolve", "Revision Requested", "Submit External Result"
            }:
                continue
            if state == "Executed" and obj.get("result_review") in {"Qualified", "Unqualified"}:
                continue
            run = metadata.get(workflow)
            if not run:
                continue
            resolution = resolution_links.get(workflow, {}) if state == "Needs Resolution" else {}
            title = clean(record["title"]) or clean(obj.get("title")) or clean(run["attributes"].get("title"))
            if not title:
                continue
            url = url or resolution.get("url")
            if not url:
                try:
                    url = f"https://www.notion.so/{UUID(page).hex}"
                except (ValueError, AttributeError):
                    pass
            actions.append({"kind": "action", "title": title, "reason": _ACTION_REASONS[state],
                            "time": at or resolution.get("time") or run["updated_at"],
                            "url": url, "workflow": workflow, "page_id": page})
        errors = metadata.list_runs(RunFilters(since="7d", scope="all", status="ERROR", page_size=12))["items"]
        for run in errors:
            workflow = run["id"]
            if run["name"] in {"scheduled_job", "recover_requested_workflow", "JobWorkflows.dispatch"}:
                continue
            row = db.execute("""SELECT error, serialization FROM operation_outputs
                WHERE workflow_uuid=? AND error IS NOT NULL
                ORDER BY function_id DESC LIMIT 1""", (workflow,)).fetchone()
            reason = describe_error(row["error"], row["serialization"]) if row else []
            source, item = item_titles(db, workflow)
            issues.append({"kind": "issue", "title": item or source or clean(run["title"]),
                           "reason": reason[0][:240] if reason else "执行出错", "time": run["updated_at"],
                           "url": None, "workflow": workflow})
    actions.sort(key=lambda item: item["time"] or 0, reverse=True)
    items = [*actions[:8], *results, *issues[:8]]
    return {"as_of": max((item["time"] for item in items if item["time"] is not None), default=None),
            "items": items}
