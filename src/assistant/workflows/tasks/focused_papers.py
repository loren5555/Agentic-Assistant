"""Find paper leads for watched Ideas and publish the saved daily edition."""

import asyncio
import shlex
from collections import deque
from datetime import datetime
from itertools import chain, zip_longest
from urllib.parse import urlsplit
from zoneinfo import ZoneInfo

from dbos import DBOS

from assistant.components.recommendations.collector.models import SearchDirection
from assistant.components.recommendations.discovery.identity import candidate_identity
from assistant.components.recommendations.discovery.models import PaperCandidate
from assistant.components.recommendations.tracking import paper_keys as _paper_keys, pool_matches
from assistant.components.recommendations.discovery.source_policy import is_openreview, is_public_web_url, primary_candidate
from assistant.components.recommendations.focused import (
    FocusedEdition, FocusedIdea, FocusedIdeaContext, FocusedPaper, MAX_FOCUSED_PAPERS,
)
from assistant.components.recommendations.focused_articles import focused_request, manuscript_gap, source_gap
from assistant.components.recommendations.focused_queries import (
    focused_queries, public_assessment, public_search_group, query_key,
)
from assistant.components.recommendations.recommender.models import visual_details
from assistant.runtime.records import digest
from logger import get_logger, trace_call
from plugins._shared.chatgpt import ChatGPTAuthError
from plugins._shared.notion.excerpts import report_text
from plugins.recommendations.sources.aminer import recommend


LEGACY_PAPER_LIMIT = 3
LEGACY_READ_BUDGET = 4
logger = get_logger("workflows.tasks.focused_papers")
FOCUSED_SOURCES = ("aminer", "arxiv")


def _is_today(day: str) -> bool:
    return day == datetime.now(ZoneInfo("Asia/Shanghai")).date().isoformat()


def _web_host(url: str) -> str:
    try:
        parts = urlsplit(url)
        if parts.scheme in {"http", "https"} and not parts.username and not parts.password:
            return parts.hostname or ""
    except ValueError:
        pass
    return ""


async def finish_focused_papers(self, day: str, mode: str = "light") -> None:
    """Preserve the normal Feed result if independent focused work fails."""
    providers = self.services.config.providers
    if self.demo or "demo" in {providers.evidence, providers.recommender}:
        return
    try:
        await self.focused_papers(day, mode)
    except Exception as error:
        logger.warning("Could not complete the local focused paper edition: day=%s error=%s.", day, type(error).__name__)
        try:
            self.save_focused_papers(FocusedEdition(day=day, mode=mode, status="unavailable", failures=["workflow"]))
        except Exception as save_error:
            logger.warning("Could not save the focused paper failure state: day=%s error=%s.", day, type(save_error).__name__)
    await self.sync_focused_dashboard(day)
    await self.sync_focused_research_feed()


@DBOS.step(name="ResearchWorkflows.sync_focused_dashboard")
async def sync_focused_dashboard(self, day: str) -> dict | None:
    """Publish committed results, including a previously saved edition on a retry."""
    if not _is_today(day):
        return
    try:
        dashboard = self.services.focused_dashboard
        if dashboard is None:
            return
        edition = self.index.focused_edition(day)
        if edition is not None:
            if await asyncio.to_thread(dashboard.publish, edition) == "inline_feed":
                return {"day": day, "status": "skipped", "reason": "inline_feed"}
            return {"day": day, "status": "verified"}
    except Exception as error:
        status = getattr(error, "status", None)
        logger.warning("Could not sync the Notion focused edition: day=%s error=%s http_status=%s.",
                       day, type(error).__name__, status if isinstance(status, int) else None)
        return {"day": day, "status": "unverified", "error_type": type(error).__name__,
                "http_status": status if isinstance(status, int) else None}


@DBOS.step(name="ResearchWorkflows.sync_focused_research_feed")
async def sync_focused_research_feed(self) -> dict | None:
    """Archive saved editions independently from their searches and Dashboard updates."""
    try:
        feed = self.services.focused_research_feed
        if feed is None:
            return
        editions = self.index.pending_focused_editions(feed.data_source_id)
    except Exception as error:
        logger.warning("Could not read the pending focused archive: error=%s.", type(error).__name__)
        return {"status": "unverified", "error_type": type(error).__name__}

    failures, first = 0, None
    for edition in editions:
        try:
            await asyncio.to_thread(_publish_edition, self.index, feed, edition)
            self.index.record_focused_feed_receipt(feed.data_source_id, edition.day)
        except Exception as error:
            failures += 1
            if first is None:
                status = getattr(error, "status", None)
                first = (edition.day, type(error).__name__, status if isinstance(status, int) else None)
    if first is not None:
        logger.warning(
            "Focused Research Feed sync incomplete: pending_editions=%d first_day=%s error=%s http_status=%s.",
            failures, *first,
        )
        return {"status": "unverified", "pending": failures, "error_type": first[1], "http_status": first[2]}
    return {"status": "verified", "archived": len(editions)}


def _publish_edition(index, feed, edition: FocusedEdition) -> None:
    """Keep at most one edition of artwork in memory, outside DBOS checkpoint results."""
    articles = []
    for paper in edition.papers:
        if paper.article_id:
            manuscript = index.focused_article(paper.article_id)
            if manuscript is None:
                raise ValueError("Missing saved focused article")
            articles.append(paper.model_copy(update={"manuscript": manuscript}))
    feed.publish(edition.model_copy(update={"papers": articles}))


@DBOS.step(name="ResearchWorkflows.should_refresh_focused_papers")
def should_refresh_focused_papers(self, day: str, mode: str = "light") -> tuple[bool, str | None, str, int, str]:
    """Checkpoint the target so recovery keeps the original reading and writing decisions."""
    target = self.settings.focused_target_count
    # Recovered schedule triggers may belong to a day before the current watches.
    if not _is_today(day):
        return False, "past_day", "tracking_context", target, mode
    edition = self.index.focused_edition(day)
    if edition and edition.papers:
        return False, "retained", "tracking_context", target, mode
    return True, None, "tracking_context", target, mode


@DBOS.step(name="ResearchWorkflows.read_focused_topics")
def read_focused_topics(self, day: str):
    return self.services.focused_ideas.list_topics() if _is_today(day) else []


@DBOS.step(name="ResearchWorkflows.read_focused_ideas")
def read_focused_ideas(self, day: str) -> tuple[list[FocusedIdeaContext], bool]:
    return self.services.focused_ideas.list_watched_ideas() if _is_today(day) else ([], False)


@DBOS.step(name="ResearchWorkflows.plan_focused_queries")
@trace_call("step", "plan_focused_queries")
async def plan_focused_queries(self, day: str, context: FocusedIdeaContext):
    observation = {"idea": context.idea}
    if not _is_today(day):
        return [], False, {**observation, "reason": "past_day"}
    try:
        plan = await self.services.recommender.plan_focused_search(context)
        groups = plan.groups
    except ChatGPTAuthError:
        raise
    except Exception as error:
        logger.warning("Could not plan focused search: %s.", type(error).__name__)
        observation["error_type"] = type(error).__name__
        groups = []
    queries = focused_queries(context, groups)
    return queries, len(queries) < 2, observation


@DBOS.step(name="ResearchWorkflows.search_focused_topic")
@trace_call("step", "search_focused_topic")
async def search_focused_topic(self, public_topic: str, day: str, source: str):
    """Keep the historical single-topic checkpoint."""
    return (await _search_focused(self, public_topic, day, source))[:2]


@DBOS.step(name="ResearchWorkflows.search_focused_group")
@trace_call("step", "search_focused_group")
async def search_focused_group(self, group: tuple[str, ...], day: str, source: str,
                               ideas: tuple[FocusedIdea, ...] = (), limit: int = LEGACY_READ_BUDGET):
    """Send only the validated public terms to the selected source."""
    if not group or public_search_group(group) != group:
        return [], "planning", {"source": source, "ideas": ideas, "status": "skipped", "reason": "invalid_query"}
    candidates, failure, observation = await _search_focused(
        self, " ".join(group), day, source, topics=group, limit=limit,
    )
    return candidates, failure, {"source": source, "ideas": ideas, **observation}


async def _search_focused(self, public_topic, day, source, *, topics=None, limit=LEGACY_READ_BUDGET):
    if not _is_today(day):
        return [], None, {"status": "skipped", "reason": "past_day", "terms": topics}
    direction = SearchDirection(query=public_topic, breadth="Core", age="year")
    terms = topics or (public_topic,)
    try:
        if source == "aminer":
            api_key = self.services.aminer_api_key
            if not api_key:
                return [], None, {"status": "skipped", "reason": "unconfigured", "terms": terms}
            papers = await recommend(direction, limit, api_key=api_key, topics=topics)
        else:
            terms = topics if topics and len(topics) > 1 else tuple(public_topic.split())
            arxiv_direction = direction.model_copy(update={"query": shlex.join(terms)})
            arxiv = self.services.focused_arxiv
            terms = arxiv.query_terms(arxiv_direction.query)
            papers, _ = await arxiv.search(
                arxiv_direction, day, limit, since="1991-01-01", log_query=topics is None,
            )
        return papers, None, {"status": "completed", "terms": terms}
    except Exception as exc:
        # Preserve diagnostic codes without recording response bodies or credentials.
        observation = {"status": "failed", "terms": terms, "error_type": type(exc).__name__}
        status = getattr(getattr(exc, "response", None), "status_code", None)
        code = getattr(exc, "platform_code", None)
        if isinstance(status, int):
            observation["http_status"] = status
        if isinstance(code, int):
            observation["platform_code"] = code
        logger.warning("Focused search unavailable: source=%s error=%s http_status=%s platform_code=%s.",
                       source, type(exc).__name__, observation.get("http_status"), observation.get("platform_code"))
        return [], source, observation


@DBOS.step(name="ResearchWorkflows.focused_paper_seen")
def focused_paper_seen(self, keys: set[str]) -> bool:
    return self.index.focused_seen(keys)


@DBOS.step(name="ResearchWorkflows.read_focused_evidence")
@trace_call("step", "read_focused_evidence")
async def read_focused_evidence(self, day: str, candidate, *, article: bool = False):
    """Request writing notes in the same read budget as the initial source check."""
    if _is_today(day):
        if article:
            return await self.services.evidence.read(candidate, for_writing=True, focused=True)
        return await self.services.evidence.read(candidate)


@DBOS.step(name="ResearchWorkflows.assess_focused_paper")
@trace_call("step", "assess_focused_paper")
async def assess_focused_paper(self, day: str, question, candidate, evidence):
    if _is_today(day):
        return await self.services.recommender.assess_focused(question, candidate, evidence)


@DBOS.step(name="ResearchWorkflows.assess_focused_idea_paper")
@trace_call("step", "assess_focused_idea_paper")
async def assess_focused_idea_paper(self, day: str, context: FocusedIdeaContext, candidate, evidence):
    if _is_today(day):
        return await self.services.recommender.assess_focused_idea(context, candidate, evidence)


@DBOS.step(name="ResearchWorkflows.write_focused_article")
@trace_call("step", "write_focused_article")
async def write_focused_article(self, day: str, paper: FocusedPaper, excerpt: str, evidence) -> dict:
    """Save the complete manuscript privately and checkpoint only its receipt."""
    receipt = {"title": paper.title, "url": paper.url}
    if not _is_today(day):
        return {**receipt, "failure": "已过当日写作日期。"}
    try:
        request = focused_request(paper.title, paper.reason, excerpt, evidence)
        article_id = digest(f"{day}:{paper.stable_id}:{paper.idea.url}:{request.model_dump_json()}")
        manuscript = self.index.focused_article(article_id)
        if manuscript is None:
            manuscript = await self.services.writer.write(request)
            if gap := manuscript_gap(manuscript, paper.url):
                logger.info("Focused manuscript rejected: title=%r reason=%s.", paper.title, gap)
                return {**receipt, "failure": gap}
            self.index.save_focused_article(article_id, manuscript)
        detail = report_text(visual_details(manuscript, "已保存专题短文"))
        return {**receipt, "article_id": article_id, "detail": detail}
    except ChatGPTAuthError:
        raise
    except Exception as exc:
        logger.warning("Focused writing unavailable: title=%r error=%s.", paper.title, type(exc).__name__)
        return {**receipt, "failure": f"短文写作或保存失败（{type(exc).__name__}）。"}


@DBOS.step(name="ResearchWorkflows.save_focused_papers")
def save_focused_papers(self, edition: FocusedEdition, skips=()):
    if _is_today(edition.day):
        saved = self.index.save_focused_edition(edition)
        return {"edition": saved, "skips": skips, "status": "saved" if saved is not None else "retained"}
    return {"edition": None, "skips": skips, "status": "past_day"}


@DBOS.workflow(name="ResearchWorkflows.focused_papers")
@trace_call("workflow", "focused_papers")
async def focused_papers(self, day: str, mode: str = "light") -> None:
    """Check current watches on each dispatch until a nonempty edition is saved."""
    refresh = self.should_refresh_focused_papers(day, mode)
    if isinstance(refresh, (tuple, list)) and len(refresh) >= 5 and refresh[2] in ("tracking", "tracking_context"):
        if refresh[1] != "past_day":
            await _track_ideas(self, day, refresh[4], refresh[3], refresh[0], legacy=refresh[2] == "tracking")
        return

    # Older runs stored a boolean here and a two-field planning/search result.
    if not (refresh[0] if isinstance(refresh, (tuple, list)) else refresh):
        return
    # A replay whose first checkpoint predates Writer must retain its step sequence.
    articles = isinstance(refresh, (tuple, list)) and len(refresh) >= 3 and refresh[2] == "articles"
    legacy = not isinstance(refresh, (tuple, list)) or len(refresh) < 4
    target = LEGACY_PAPER_LIMIT if legacy else refresh[3]
    read_budget = LEGACY_READ_BUDGET if legacy else target + 1
    try:
        ideas, incomplete_ideas = self.read_focused_ideas(day)
    except Exception as exc:
        logger.warning("Could not read focused Idea watches: %s.", type(exc).__name__)
        self.save_focused_papers(FocusedEdition(day=day, status="unavailable", failures=["ideas"]))
        return
    if not ideas:
        self.save_focused_papers(FocusedEdition(
            day=day, status="unavailable" if incomplete_ideas else "no_topics",
            ideas=None if incomplete_ideas else [], failures=["ideas"] if incomplete_ideas else [],
        ))
        return

    plans, failures, papers, seen, served, skips = [], [], [], set(), set(), []
    if incomplete_ideas:
        failures.append("ideas")
    for context in ideas:
        groups, incomplete = (await self.plan_focused_queries(day, context))[:2]
        if incomplete:
            failures.append("planning")
        if groups:
            plans.append((context, groups))
        else:
            skips.extend({"idea": context.idea, "source": source, "reason": "no_queries"}
                         for source in FOCUSED_SOURCES)

    for source in FOCUSED_SOURCES:
        # Only old checkpoints excluded an Idea after its first AMiner selection.
        eligible = [(context, groups) for context, groups in plans if context.idea.url not in served]
        skips.extend({"idea": context.idea, "source": source, "reason": "covered"}
                     for context, _ in plans if context.idea.url in served)
        if len(papers) >= target:
            skips.extend({"idea": context.idea, "source": source, "reason": "limit" if legacy else "target"}
                         for context, _ in eligible)
            break
        if not eligible:
            break
        batches = await _search_ideas(self, day, source, eligible, failures, read_budget)
        turns = deque((context, batch, []) for (context, _), batch in zip(eligible, batches, strict=True))
        # Finish a pair of reads before checking the target, even with just one Idea.
        # Duplicates in shared search groups leave the same Idea next in line.
        reads = 0
        while turns:
            context, batch, checked = turns.popleft()
            previous = len(checked)
            for candidate in batch:
                paper = await _read_lead(self, day, context, candidate, source, seen, checked, failures,
                                         articles=articles, skips=skips)
                if paper is not None:
                    papers.append(paper)
                    seen.update(paper.keys)
                    if legacy:
                        served.add(context.idea.url)
                if legacy or len(checked) > previous:
                    reads += 1
                    if len(checked) < read_budget:
                        turns.append((context, batch, checked))
                    break
            if len(papers) >= MAX_FOCUSED_PAPERS or (len(papers) >= target and (legacy or reads % 2 == 0)):
                break

    status = "ready" if papers else "unavailable" if failures else "no_matches"
    self.save_focused_papers(FocusedEdition(day=day, status=status, papers=papers,
                                           ideas=[context.idea for context in ideas],
                                           failures=list(dict.fromkeys(failures))), skips)


async def _search_ideas(self, day, source, plans, failures, read_budget):
    ideas_by_query = {}
    for context, groups in plans:
        for group in groups:
            ideas_by_query.setdefault(query_key(group), []).append(context.idea)
    cached, batches = {}, []
    for _, groups in plans:
        per_group = []
        for group in groups:
            key = query_key(group)
            if key not in cached:
                outcome = await self.search_focused_group(group, day, source, tuple(ideas_by_query[key]), read_budget)
                candidates, failure = outcome[:2]
                cached[key] = candidates
                if failure:
                    failures.append(failure)
            per_group.append(cached[key])
        # A new theme's top result precedes lower-ranked results from earlier themes.
        batches.append(candidate for candidate in chain.from_iterable(zip_longest(*per_group)) if candidate is not None)
    return batches


async def _read_lead(self, day, context, raw_candidate, source, seen, checked, failures, *,
                     articles, skips, verified=None, report_duplicates=False):
    """Only count a new result after verifying both excerpts and completing the article."""
    if raw_candidate is None or raw_candidate.demo or not _web_host(raw_candidate.url):
        return None
    sources = [source for source in raw_candidate.quality.sources if _web_host(source)]
    quality = raw_candidate.quality.model_copy(update={"sources": sources})
    candidate = primary_candidate(raw_candidate.model_copy(update={"quality": quality, "discovery_reason": ""}))
    if candidate is None or not _web_host(candidate.url):
        return None

    def duplicate(keys, *, repeated):
        """Distinguish a prior publication from a duplicate in the current edition."""
        if not repeated and not self.focused_paper_seen(keys):
            return False
        if report_duplicates:
            skips.append({"title": candidate.title, "source": source,
                          "reason": "seen_this_run" if repeated else "seen_before"})
        return True

    keys = _paper_keys(candidate)
    if duplicate(keys, repeated=keys & seen or any(keys & previous for previous in checked)):
        return None
    checked.append(keys)
    try:
        evidence = await self.read_focused_evidence(day, candidate, article=articles)
        if evidence is None:
            return None
        if articles:
            gap = source_gap(candidate, evidence)
            if gap:
                failures.append("evidence")
                skips.append({"title": candidate.title, "source": source, "gap": gap})
                logger.info("Focused source rejected: title=%r reason=%s.", candidate.title, gap)
                return None
            if verified is not None:
                # Rebuild the record from verified primary fields. Never merge an
                # Idea, a discovery explanation or a reading report into the Pool.
                record = evidence.resolved_source
                public = PaperCandidate(id="", title=record.title, url=record.url, doi=record.doi,
                                        published_date=record.attributable_date())
                public.id = candidate_identity(public)
                verified[public.id] = public
            keys |= _paper_keys(candidate.model_copy(update={
                "url": evidence.resolved_source.url, "doi": evidence.resolved_source.doi,
            }))
        else:
            host = _web_host(evidence.source_url)
            if (not evidence.primary_source or not evidence.text.strip() or not host or is_openreview(evidence.source_url)
                    or host == "aminer.cn" or host.endswith(".aminer.cn")):
                failures.append("evidence")
                return None
    except Exception as exc:
        failures.append("evidence")
        logger.warning("Focused source reading unavailable: %s.", type(exc).__name__)
        return None
    keys |= _paper_keys(candidate.model_copy(update={"url": evidence.source_url}))
    if duplicate(keys, repeated=keys & seen):
        return None
    try:
        assessment = await self.assess_focused_idea_paper(day, context, candidate, evidence)
        if assessment is None:
            return None
        reason = " ".join(assessment.reason.split())
        excerpt = " ".join(assessment.source_excerpt.split())
        anchor = " ".join(assessment.idea_excerpt.split())
        if not reason:
            return None
        idea_notes = (context.notes, *context.research_fields.values())
        if (not excerpt or excerpt not in " ".join(evidence.text.split()) or len(anchor) < 8
                or not any(anchor in " ".join(note.split()) for note in idea_notes)):
            failures.append("assessment")
            if articles:
                skips.append({"title": candidate.title, "source": source, "gap": "论文或 Idea 摘录未能与原文对应。"})
            return None
    except ChatGPTAuthError:
        raise
    except Exception as exc:
        failures.append("assessment")
        logger.warning("Focused paper assessment unavailable: %s.", type(exc).__name__)
        return None
    paper = FocusedPaper(title=candidate.title, url=evidence.source_url, idea=context.idea,
                         reason=reason, search_source=source, keys=keys)
    if not articles:
        return paper
    if (len(excerpt) < 8 or excerpt.casefold() in candidate.title.casefold()
            or not public_assessment(context, reason, anchor)):
        failures.append("assessment")
        skips.append({"title": candidate.title, "source": source, "gap": "原文摘录不足或关联说明不宜交给写作者。"})
        return None
    receipt = await self.write_focused_article(day, paper, excerpt, evidence)
    if not receipt.get("article_id"):
        failures.append("writing")
        return None
    paper.article_id = receipt["article_id"]
    return paper


async def _acquire_tracking(self, day, mode, context, failures, skips, *, legacy=False):
    """Acquire each watch independently so its history never steers another watch."""
    key = digest(context.idea.page_id or context.idea.url)
    fingerprint = digest(context.model_dump_json())
    result = self.tracking_batch(day, mode, key, fingerprint)
    if result is None:
        if legacy:
            # A saved "tracking" refresh must retain its original DBOS step order.
            groups, incomplete, _ = await self.extract_tracking_topics(context)
            if incomplete:
                failures.append("planning")
            if not groups:
                skips.append({"idea": context.idea, "source": "codex", "reason": "no_queries"})
                return None
            request = self.tracking_brief(day, mode, key, groups)
        else:
            request = self.tracking_brief(day, mode, key, [], context=context)
            if not (request.research_context or request.active_topics):
                failures.append("planning")
                skips.append({"idea": context.idea, "source": "codex", "reason": "no_queries"})
                return None
        result = await self.collect_tracking(request)
        self.save_tracking_history(day, key, fingerprint, result)
    if result.failures or result.discovery.source_failures:
        failures.append("collector")
    return result.discovery


def _lead_source(candidate: PaperCandidate) -> str:
    """Attribute the actual channel when the Collector supplied an unambiguous one."""
    channels = {source.casefold() for source in candidate.discovery_sources}
    if channels.intersection({"public web", "codex web"}):
        channels.add("web")
    channels &= {"aminer", "arxiv", "web"}
    return channels.pop() if len(channels) == 1 else "codex"


async def _rank_tracking(self, discovery, pool, blocked, failures):
    """Rank fresh and matching public papers together, retaining a fallback order."""
    topics = discovery.active_topics
    candidates, sources, excluded = [], {}, set(blocked)
    collected = ((candidate, _lead_source(candidate)) for candidate in discovery.candidates)
    available = ((candidate, "pool") for candidate in pool if pool_matches(candidate, topics))
    for candidate, source in chain(collected, available):
        if candidate.kind != "Paper" or candidate.demo or not is_public_web_url(candidate.url):
            continue
        keys = _paper_keys(candidate)
        if keys & excluded:
            continue
        excluded.update(keys)
        identity = candidate_identity(candidate)
        sources[identity] = source
        candidates.append(candidate.model_copy(update={"id": identity}))
        if len(candidates) >= 100:
            break
    if len(candidates) > 1:
        try:
            candidates = await self.rank_tracking(candidates, topics)
        except ChatGPTAuthError:
            raise
        except Exception as exc:
            logger.warning("Tracking ranking unavailable: %s.", type(exc).__name__)
            failures.append("ranking")
    return iter((candidate, sources[candidate.id]) for candidate in candidates)


async def _track_ideas(self, day: str, mode: str, target: int, publish: bool, *, legacy=False) -> None:
    """Keep acquisition reusable while publishing at most one nonempty edition per day."""
    try:
        ideas, incomplete = self.read_focused_ideas(day)
    except Exception as exc:
        logger.warning("Could not read focused Idea watches: %s.", type(exc).__name__)
        ideas, incomplete = [], True
    failures = ["ideas"] if incomplete else []
    skips, discoveries = [], []
    for context in ideas:
        try:
            discovery = await _acquire_tracking(self, day, mode, context, failures, skips, legacy=legacy)
        except ChatGPTAuthError:
            # Another watch may have a public seed or a reusable batch.
            logger.warning("Tracking authentication failed for one watch.")
            failures.append("collector")
            continue
        if discovery is not None:
            discoveries.append((context, discovery))
    if not publish:
        return

    turns, papers, verified, seen = deque(), [], {}, set()
    pool, blocked = [], set()
    if discoveries:
        pool, blocked, unavailable = self.read_tracking_pool()
        if unavailable:
            failures.append("pool")
        seen.update(blocked)
        for context, discovery in discoveries:
            batch = await _rank_tracking(self, discovery, pool, blocked, failures)
            turns.append((context, batch, []))

    reads = 0
    while turns:
        context, batch, checked = turns.popleft()
        previous = len(checked)
        for candidate, source in batch:
            paper = await _read_lead(self, day, context, candidate, source, seen, checked, failures,
                                     articles=True, skips=skips, verified=verified, report_duplicates=not legacy)
            if paper is not None:
                papers.append(paper)
                seen.update(paper.keys)
            # Duplicates do not use the watch's opportunity to offer a new article.
            if len(checked) > previous:
                reads += 1
                # Keep the former two-source reading allowance, independent of
                # which channels the Collector chose for this particular watch.
                if len(checked) < 2 * (target + 1):
                    turns.append((context, batch, checked))
                break
        if len(papers) >= MAX_FOCUSED_PAPERS or (len(papers) >= target and reads % 2 == 0):
            break

    if verified:
        known = set().union(*(_paper_keys(candidate) for candidate in pool))
        fresh = [record for record in verified.values() if not _paper_keys(record) & (known | blocked)]
        if fresh and self.store_tracking_pool(day, fresh)["failure"]:
            failures.append("pool")
    if papers:
        status = "ready"
    elif failures:
        status = "unavailable"
    else:
        status = "no_matches" if ideas else "no_topics"
    self.save_focused_papers(FocusedEdition(
        day=day, mode=mode, status=status, papers=papers, failures=list(dict.fromkeys(failures)),
        ideas=[context.idea for context in ideas] if ideas or not incomplete else None,
    ), skips)
