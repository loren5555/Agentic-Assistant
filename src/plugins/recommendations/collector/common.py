"""Prepare public search inputs and combine attributed collection results."""

import shlex

from assistant.components.recommendations.categories import CATEGORIES
from assistant.components.recommendations.discovery.identity import candidate_identity
from assistant.components.recommendations.discovery.models import ColumnCollectionReport
from assistant.components.recommendations.discovery.source_policy import is_public_web_url, primary_candidate
from assistant.components.recommendations.focused_queries import public_search_phrase


def requested_columns(request):
    """Retain the requested order and accept briefs saved before column selection."""
    return list(dict.fromkeys(getattr(request, "columns", CATEGORIES)))


def public_query(query: str, max_keywords: int) -> str:
    """Accept short technical terms and preserve explicit phrase grouping."""
    try:
        words = shlex.split(query)
    except ValueError:
        return ""
    terms = [word.casefold() if len(word) == 1 and word.isalpha() else public_search_phrase(word)
             for word in words]
    return shlex.join(terms[:max_keywords]) if terms and all(terms) else ""


def interest_queries(request, max_keywords: int) -> list[str]:
    """Use positive catalog titles as keywords and keep their definitions local."""
    interests = sorted(request.interests, key=lambda interest: interest.priority, reverse=True)
    return list(dict.fromkeys(
        query for interest in interests
        if interest.priority > 0 and not interest.id.startswith("avoid:")
        and public_search_phrase(interest.title)
        and (query := public_query(interest.title, max_keywords))
    ))[:request.max_queries]


def active_queries(request, max_keywords: int) -> list[str]:
    """Bound the public terms from the active watch by the same source keyword limit."""
    if getattr(request, "purpose", "exploration") != "tracking":
        return []
    return list(dict.fromkeys(query for topic in getattr(request, "active_topics", [])
                              if (query := public_query(topic, max_keywords))))[:request.max_queries]


def new_reports(request):
    reports = {column: ColumnCollectionReport() for column in requested_columns(request)}
    focus_note = getattr(request, "focus_note", "")
    if focus_note and "Mainline Deep Read" in reports:
        reports["Mainline Deep Read"].notes.append(focus_note)
    return reports


def merge_candidates(candidates):
    """Unify exact identities and version-independent aliases with their provenance."""
    groups = {}
    identities = {}
    for position, candidate in enumerate(candidates):
        keys = {candidate_identity(candidate), candidate_identity(candidate.model_copy(update={"doi": ""}))}
        matching = sorted({identities[key] for key in keys if key in identities})
        group = matching[0] if matching else position
        if not matching:
            groups[group] = candidate.model_copy(deep=True)
        else:
            previous = groups[group]
            for duplicate in [candidate, *(groups.pop(other) for other in matching[1:])]:
                previous.doi = previous.doi or duplicate.doi
                previous.published_date = previous.published_date or duplicate.published_date
                previous.openreview_forum = previous.openreview_forum or duplicate.openreview_forum
                previous.discovery_sources = list(dict.fromkeys(previous.discovery_sources + duplicate.discovery_sources))
                previous.quality.sources = list(dict.fromkeys(previous.quality.sources + duplicate.quality.sources))
                previous.column_hints = list(dict.fromkeys(
                    getattr(previous, "column_hints", []) + getattr(duplicate, "column_hints", [])
                ))
            for key, owner in identities.items():
                if owner in matching[1:]:
                    identities[key] = group
        identities.update(dict.fromkeys(keys, group))
    return list(groups.values())


def attributed_candidate(candidate):
    """Accept an attributable lead or a title awaiting identity resolution."""
    if candidate.demo or not candidate.title.strip():
        return None
    try:
        candidate = primary_candidate(candidate)
    except ValueError:
        return None
    if candidate is None or (candidate.url and not is_public_web_url(candidate.url)):
        return None
    sources = [source for source in candidate.quality.sources if is_public_web_url(source)]
    return candidate.model_copy(update={"quality": candidate.quality.model_copy(update={"sources": sources})})


def fill_reports(reports, candidates):
    for column, report in reports.items():
        report.candidate_titles = [candidate.title for candidate in candidates
                                   if column in getattr(candidate, "column_hints", [])]
        report.found = len(report.candidate_titles)
