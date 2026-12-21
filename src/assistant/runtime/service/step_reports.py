"""Turn selected checkpoint facts into readable work reports."""

import re
import shlex
from urllib.parse import urlsplit

from assistant.components.recommendations.focused_queries import query_key
from assistant.runtime.invocations import redact_text
from plugins._shared.notion.excerpts import report_text


OPAQUE = re.compile(r"^(?:[\w-]+:)?[\da-f-]{32,}$|^gAS[A-Za-z0-9+/=]{16,}$", re.I)
SOURCES = {"aminer": "AMiner API", "arxiv": "arXiv"}
SKIP_REASONS = {
    "past_day": "该检索日期已过。",
    "unconfigured": "该来源未配置 API 凭据。",
    "invalid_query": "关键词未通过公开检索校验。",
    "no_queries": "本轮未生成可用关键词。",
    "covered": "本轮已为该 Idea 选出论文，未继续检索此来源。",
    "limit": "本轮入选数量已达到上限。",
}
FAILURE_STAGES = {"ideas": "读取 Idea", "planning": "规划关键词", "evidence": "读取论文证据",
                  "assessment": "评估论文与 Idea 的关联", "workflow": "运行 Idea 检索", **SOURCES}
BREADTH = {"Core": "核心", "Broader": "拓展", "Neighboring": "相邻", "Cross-disciplinary": "跨学科"}
AGES = {"week": "一周", "month": "一月", "quarter": "一季度", "half_year": "半年",
        "year": "一年", "three_years": "三年", "older": "更早"}


def values(obj):
    return obj if isinstance(obj, dict) else getattr(obj, "__dict__", {})


def clean(value):
    if not isinstance(value, str) or OPAQUE.fullmatch(value.strip()):
        return ""
    return redact_text(report_text(value.strip()[:9000]))[:8000]


def saved_url(value):
    candidate = value if isinstance(value, str) else values(value).get("url")
    return clean(candidate) if isinstance(candidate, str) and candidate.startswith(("https://", "http://")) else None


def _report_url(value):
    url = saved_url(value)
    if url and "[redacted]" not in url:
        try:
            parts = urlsplit(url)
            if parts.hostname and parts.username is None and parts.password is None:
                return url
        except ValueError:
            pass
    return None


def item(text, *, url=None, detail=None):
    return {"text": clean(text), "url": _report_url(url), "detail": clean(detail)}


def titled(value, *, detail=None):
    obj = values(value)
    return item(obj.get("title"), url=obj.get("url"), detail=detail)


def section(title, items):
    return {"title": title, "items": [entry for entry in items if entry["text"]]}


def report(summary, *sections):
    return {"summary": summary, "sections": [group for group in sections if group["items"]]}


def _subject(items):
    return "、".join(entry["text"] for entry in items if entry["text"])


def _source(value):
    name = clean(value)
    return SOURCES.get(name, name)


def _queries(groups):
    return [item(" · ".join(group)) for group in groups if isinstance(group, (list, tuple))
            and all(isinstance(term, str) for term in group)]


def _direction(value):
    obj = values(value)
    scope = " · ".join(filter(None, (BREADTH.get(obj.get("breadth")), AGES.get(obj.get("age")),
                                      clean(obj.get("reason")))))
    return item(obj.get("query"), detail=scope)


def _collection_brief(value, following):
    obj = values(value)
    mode = {"light": "轻量检索", "deep": "深度探索"}.get(obj.get("mode"), "本次检索")
    interests = [titled(interest, detail=("降低优先级" if values(interest).get("id", "").startswith("avoid:")
                                        else values(interest).get("description")))
                 for interest in obj.get("interests", [])]
    priorities = []
    for cell in obj.get("coverage", []):
        data = values(cell)
        if data.get("deficit", 0) > 0:
            name = " · ".join(filter(None, (BREADTH.get(data.get("breadth")), AGES.get(data.get("age")))))
            priorities.append(item(name, detail=(f"已发布 {data['published']} 项，池中有 {data['available']} 项。"
                                                 if "published" in data and "available" in data else "")))
    directions = values(following).get("directions")
    if directions is None:
        focus = [item("后续收集的具体检索方向未记录。")]
    else:
        focus = [_direction(direction) for direction in directions] or [item("后续收集未形成检索方向。")]
    columns = [item(column) for column in obj.get("columns", [])]
    subject = (_subject(columns) if obj.get("targeted") else
               _subject([_direction(direction) for direction in (directions or [])[:2]] or interests[:2]))
    return subject, report(f"为{mode}整理研究兴趣、已有检索方向和近期覆盖缺口。",
                           section("本轮检索栏目", columns),
                           section("后续收集确定的检索方向", focus), section("本轮参考的研究兴趣", interests),
                           section("已有的检索方向", [_direction(d) for d in obj.get("directions", [])]),
                           section("近期覆盖缺口", priorities))


def _discovery(value, *, collected=False):
    obj = values(value)
    discovery = values(obj.get("discovery")) if collected else obj
    candidates = discovery.get("candidates", [])
    by_source = {}
    for candidate in candidates:
        sources = values(candidate).get("discovery_sources") or ["检索来源未记录"]
        for source in sources:
            by_source.setdefault(_source(source), []).append(titled(candidate))
    failures = {**(discovery.get("source_failures") or {}), **(obj.get("failures") or {})}
    failure_items = [item(_source(key.split(":", 1)[0]), detail=reason) for key, reason in failures.items()]
    columns = discovery.get("column_reports") or {}
    return "", report(f"共保留 {len(candidates)} 项供后续筛选的检索候选。",
                      section("确定的检索方向", [_direction(d) for d in obj.get("directions", [])]),
                      *(section(column, _column_collection(data, "检索")) for column, data in columns.items()),
                      *(section(source, results) for source, results in by_source.items() if not columns),
                      section("来源错误", failure_items),
                      section("检索记录", [item(note) for note in discovery.get("notes", [])]))


def _column_collection(value, stage):
    details = values(value)
    if not details:
        return []
    sources = "、".join(filter(None, (_source(source) for source in details.get("channels", []))))
    entries = [item(f"{stage}找到 {details.get('found', 0)} 项候选。", detail=sources)]
    entries.extend(item(query, detail=f"{stage}查询") for query in details.get("queries", []))
    entries.extend(item(title, detail=f"{stage}发现") for title in details.get("candidate_titles", []))
    entries.extend(item(note) for note in details.get("notes", []))
    entries.extend(item(reason, detail=f"{stage}来源问题") for reason in details.get("failures", []))
    return entries


def _recommendation_edition(value):
    edition = values(value)
    selected, published = edition["selected_count"], edition["published_count"]
    summary = f"读了 {edition['reading_attempts']} 项候选，入选 {selected} 项，发布 {published} 项。"
    if edition.get("demo"):
        summary += "本轮包含演示材料。"
    if published < edition["target_count"] and not edition.get("demo"):
        summary += f"本日目标为 {edition['target_count']} 项。"
    columns = []
    for column, data in edition["edition_columns"].items():
        entries = [*_column_collection(data.get("initial"), "初次收集"),
                   *_column_collection(data.get("refill"), "补采")]
        for group, label in (("qualified", "合格"), ("published", "已发布"), ("rejected", "未通过")):
            for result in data.get(group, []):
                detail = " · ".join(filter(None, (label, clean(result.get("detail")))))
                entries.append(titled(result, detail=detail))
        entries.extend(item(note) for note in data.get("notes", []))
        columns.append(section(column, entries))
    failures = [item(reason, detail=_source(source)) for source, reason in edition.get("source_failures", {}).items()]
    return "", report(summary, section("本轮主线研究重点", [item(topic) for topic in edition.get("active_topics", [])]),
                      *columns, section("来源和制作问题", failures))


def _idea_read(value, name):
    if name == "read_focused_topics":
        ideas, incomplete = value, False
    else:
        ideas, incomplete = value[:2]
    entries = [titled(values(idea).get("idea"), detail=values(idea).get("public_topic")) for idea in ideas]
    summary = f"读取了 {len(entries)} 个跟踪中的 Idea。" if entries else "本步骤未得到可用的 Idea。"
    if incomplete:
        summary += "部分 Idea 的研究记录读取失败。"
    return _subject(entries), report(summary, section("本轮检查的 Idea", entries))


def _idea_plan(value, fallback_idea):
    groups, incomplete = value[:2]
    obj = values(value[2]) if len(value) > 2 else {}
    idea = titled(obj.get("idea") or fallback_idea)
    if obj.get("reason") == "past_day":
        summary = "已跳过检索规划。" + SKIP_REASONS["past_day"]
    else:
        summary = f"确定了 {len(groups)} 组可公开检索的关键词。" if groups else "未得到可用的公开检索关键词。"
        if error_type := clean(obj.get("error_type")):
            summary += f"自动规划失败（{error_type}）。" + ("以下为保留的公开检索主题。" if groups else "")
        elif incomplete:
            summary += "关键词少于两组，检索规划未完成。"
    return idea["text"], report(summary, section("检查的 Idea", [idea]), section("检索关键词（按组）", _queries(groups)),
                                section("记录范围", [item("该历史记录未保留可确认的 Idea 标题。")]
                                        if not idea["text"] else []))


def _historical_query(candidates, source, planned):
    reasons = {values(candidate).get("discovery_reason") or "" for candidate in candidates}
    if source == "aminer":
        reasons = {re.sub(r" \(AMiner publication year: \d{4}\)$", "", reason) for reason in reasons}
    if len(reasons) != 1 or source not in SOURCES:
        return [], []
    matches = set()
    for _, groups in planned:
        for group in groups:
            terms = group
            if source == "arxiv" and len(group) == 1:
                terms = tuple(group[0].split())
            recorded_query = shlex.join(terms) if source == "arxiv" else " ".join(terms)
            if recorded_query in reasons:
                matches.add(tuple(terms))
    if len(matches) != 1:
        return [], []
    terms = next(iter(matches))
    # An arXiv group may have been reused or omitted for an Idea that was served
    # by AMiner. The historical result alone does not identify which consumer won.
    ideas = []
    if source == "aminer":
        key = query_key(terms)
        ideas = [titled(idea) for idea, groups in planned if any(query_key(group) == key for group in groups)]
    return terms, ideas


def _failure_detail(obj):
    return " · ".join(filter(None, (
        clean(obj.get("error_type")),
        f"HTTP {obj['http_status']}" if isinstance(obj.get("http_status"), int) else "",
        f"平台码 {obj['platform_code']}" if isinstance(obj.get("platform_code"), int) else "",
    )))


def _idea_search(value, planned):
    candidates, failure = value[:2]
    obj = values(value[2]) if len(value) > 2 else {}
    ideas = [titled(idea) for idea in obj.get("ideas", [])]
    source_key = obj.get("source")
    terms = obj.get("terms", [])
    notes = []
    if not obj:
        source_keys = {key for candidate in candidates for key in values(candidate).get("discovery_sources", [])}
        if failure in SOURCES:
            source_key = failure
        elif len(source_keys) == 1:
            source_key = next(iter(source_keys))
        terms, ideas = _historical_query(candidates, source_key, planned)
        if not terms:
            notes.append(item("该次检索的关键词组未记录。"))
        if not ideas:
            notes.append(item("该次检索对应的 Idea 未记录。"))
    source = _source(source_key) or "检索来源未记录"
    if obj.get("status") == "skipped" or failure == "planning":
        summary = f"{source}未调用。{SKIP_REASONS.get(obj.get('reason'), SKIP_REASONS['invalid_query'])}"
    elif obj.get("status") == "failed" or failure:
        reason = _failure_detail(obj)
        summary = f"{source}检索失败。" if not reason else f"{source}检索失败（{reason}）。"
    elif candidates:
        summary = f"{source}找到 {len(candidates)} 篇候选论文。"
    elif obj.get("status") == "completed":
        summary = f"{source}已检索，本组未找到候选论文。"
    else:
        summary = "历史检查点没有候选论文，无法确认当时是否调用了来源。"
    papers = [titled(candidate, detail=values(candidate).get("discovery_reason") if not obj and not terms else None)
              for candidate in candidates]
    keywords = _queries([terms])
    work = report(summary, section("对应的 Idea", ideas), section("检索关键词", keywords),
                  section("找到的候选论文", papers), section("记录范围", notes))
    work["preview"] = " ｜ ".join(filter(None, (_subject(keywords), summary)))
    return _subject(ideas), work, source


def _idea_edition(value):
    obj = values(value)
    edition = values(obj.get("edition"))
    statuses = {"retained": "同日已有入选结果，本轮沿用已有简报。", "past_day": "简报日期已过，未写入本轮结果。"}
    if edition:
        count = len(edition.get("papers", []))
        summaries = {"no_topics": "本轮没有可用的 Idea。", "no_matches": "本轮没有论文入选。",
                     "unavailable": "本轮未能完成 Idea 推荐，没有论文入选。"}
        summary = summaries.get(edition.get("status"), f"本轮有 {count} 篇论文入选已保存的简报。")
    else:
        summary = statuses.get(obj.get("status"), "历史检查点未保留本轮入选清单。")
    selected = []
    for paper in edition.get("papers", []):
        data = values(paper)
        detail = " · ".join(filter(None, (clean(values(data.get("idea")).get("title")),
                                           _source(data.get("search_source")), clean(data.get("reason")))))
        selected.append(titled(paper, detail=detail))
    skips = [titled(data.get("idea"), detail=_source(data.get("source")) + "未调用。" + SKIP_REASONS[data["reason"]])
             for data in map(values, obj.get("skips", [])) if data.get("reason") in SKIP_REASONS]
    failures = [item(FAILURE_STAGES.get(failure, failure)) for failure in edition.get("failures", [])]
    return "", report(summary, section("本轮入选论文", selected), section("未调用的来源", skips),
                      section("未完成的环节", failures))


def _paper_evidence(value):
    obj = values(value)
    summary = "已取得论文原始材料。" if obj.get("primary_source") else "未取得可供核验的论文原始材料。"
    if obj.get("full_text"):
        summary += "阅读范围为全文。"
    resolved = values(obj.get("resolved_source"))
    date_record = item(resolved.get("published_date"), url=resolved.get("date_source_url"), detail=resolved.get("date_evidence"))
    return clean(resolved.get("title")), report(summary, section("材料与范围", [item("打开读取的来源", url=obj.get("source_url"))
                                                   if obj.get("source_url") else item("来源未记录"),
                                                   item(obj.get("reading_scope")), item(obj.get("summary"))]),
                      section("找到的日期依据", [date_record] if date_record["url"] and date_record["detail"] else []),
                      section("证据局限", [item(obj.get("failure")), *[item(note) for note in obj.get("limitations", [])]]))


def build_report(name, value, lines, errors, *, following=None, fallback_idea=None, planned=(), checkpoint=None):
    """Return the observed subject, reusable report sections, and actual search source."""
    sequence = isinstance(value, (list, tuple))
    paired = sequence and len(value) >= 2 and isinstance(value[0], (list, tuple))
    if checkpoint == "error":
        summary = "步骤执行失败。" if errors else "步骤执行失败。检查点未保留错误详情。"
        return "", report(summary, section("失败记录", [item(line) for line in errors])), ""
    if name == "collection_brief" and "interests" in values(value):
        subject, work = _collection_brief(value, following)
    elif name in {"collect", "discover"} and values(value):
        subject, work = _discovery(value, collected=name == "collect")
    elif (name == "read_focused_ideas" and paired) or (name == "read_focused_topics" and sequence):
        subject, work = _idea_read(value, name)
    elif name == "plan_focused_queries" and paired:
        subject, work = _idea_plan(value, fallback_idea)
    elif name in {"search_focused_group", "search_focused_topic"} and paired:
        return _idea_search(value, planned)
    elif name == "should_refresh_focused_papers" and (isinstance(value, bool) or (sequence and len(value) >= 2)):
        refresh, reason = (value, None) if isinstance(value, bool) else value[:2]
        reasons = {"retained": "今日已有入选论文，沿用已保存的简报。", "past_day": SKIP_REASONS["past_day"]}
        summary = "本轮将检查跟踪中的 Idea。" if refresh else (
            "本轮未重新检索。" + reasons.get(reason, "检查点未记录跳过原因。"))
        subject, work = "", report(summary)
    elif name == "save_focused_papers" and checkpoint == "saved":
        subject, work = _idea_edition(value)
    elif name in {"sync_focused_dashboard", "sync_focused_research_feed"}:
        obj = values(value)
        if obj.get("status") == "verified":
            summary = "Notion 简报已核验。" if name == "sync_focused_dashboard" else f"本次归档 {obj['archived']} 期。"
        elif obj.get("status") == "unverified":
            summary = "同步未确认。" + _failure_detail(obj)
        else:
            summary = "未执行同步或历史检查点未保存同步结果。"
        subject, work = clean(obj.get("day")), report(summary)
    elif name == "save_report" and "edition_columns" in values(value):
        subject, work = _recommendation_edition(value)
    elif name == "publish" and "detail" in values(value):
        subject = clean(values(value).get("title"))
        work = report(clean(values(value)["detail"]), section("已发布文章", [titled(value)]))
    elif name in {"read", "read_focused_evidence", "prepare_article"} and "primary_source" in values(value):
        subject, work = _paper_evidence(value)
    elif name in {"assess_focused_idea_paper", "assess_focused_paper"} and checkpoint == "saved":
        obj = values(value)
        subject, work = "", report(clean(obj.get("reason")) or "本步骤未给出论文推荐理由。",
                                   section("论文依据", [item(obj.get("source_excerpt"))]),
                                   section("Idea 依据", [item(obj.get("idea_excerpt"))]))
    else:
        entries = [item("打开成果页面", url=line) if _report_url(line) else item(line) for line in lines]
        summary = "" if entries else "工作结果未记录。"
        subject, work = "", report(summary, section("保存的工作结果", entries))
    return subject, work, ""
