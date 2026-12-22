"""Bind an Idea article to a specific work and a public, evidence-backed brief."""

import re
from urllib.parse import unquote, urlsplit

from assistant.components.execution.writer.models import Manuscript, WritingRequest
from assistant.components.recommendations.discovery.models import PaperCandidate
from assistant.components.recommendations.evidence_reader.models import (
    PaperEvidence, conflicting_authors, is_primary_evidence_url,
)
from assistant.components.recommendations.recommender.policy import has_substantive_evidence
from assistant.runtime.agent_context import load_instructions


_ARXIV_LINK = re.compile(
    r"https://arxiv\.org/(?:abs|pdf|html)/(\d{4}\.\d{4,5})(v\d+)?(?:\.pdf)?(?:#[\w.:-]+)?",
)
_CITATION = re.compile(r'''(?<![a-zA-Z0-9_=/?:&%])https?://[^\s<>()"。，；、】」]+''')


def is_paper_page(url: str) -> bool:
    """Reject directories and common secondary sources even when flagged as primary."""
    if not is_primary_evidence_url(url):
        return False
    parts = urlsplit(url)
    host = (parts.hostname or "").lower().rstrip(".")
    if any(host == index or host.endswith("." + index) for index in (
        "dblp.org", "researchgate.net", "paperswithcode.com", "huggingface.co",
        "scispace.com", "arxiv-sanity.com", "connectedpapers.com", "openalex.org",
        "medium.com", "alphaxiv.org", "papers.cool", "arxiv.org.cn", "pubmed.ncbi.nlm.nih.gov",
    )):
        return False
    path = unquote(parts.path).strip("/").casefold()
    if host in {"arxiv.org", "www.arxiv.org", "export.arxiv.org"}:
        return bool(re.fullmatch(r"(?:abs|pdf|html)/(?:\d{4}\.\d{4,5}|[a-z.-]+/\d{7})(?:v\d+)?(?:\.pdf)?", path))
    if not path:
        return False
    return not re.fullmatch(
        r"(?:.*[/_-])?(?:publications?|pubs?|papers|bibliography|research|search|catalog|proceedings|"
        r"index|home|profile|articles|abstracts|preprints|论文列表|发表论文)(?:[_.-]?(?:list|\d{4}))?"
        r"(?:\.(?:s?html?|php|aspx?))?", path,
    )


def source_gap(candidate: PaperCandidate, evidence: PaperEvidence) -> str:
    """Identify why a reading cannot support an independent article."""
    source = getattr(evidence, "resolved_source", None)
    if not evidence.primary_source or not evidence.text.strip() or source is None:
        return "未核实原始论文或作者材料。"
    if not all(is_paper_page(url) for url in (source.url, source.identity_source_url, evidence.source_url)):
        return "来源是目录、索引、二手页面或无效链接。"
    if (not source.matches(candidate, evidence.quality.authors, content_url=evidence.source_url)
            or conflicting_authors(candidate.quality.authors, evidence.quality.authors)):
        return "摘录、论文标题、作者或标识未能对应同一篇工作。"
    if not has_substantive_evidence(evidence) or not evidence.reading_scope.strip() or not evidence.summary.strip():
        return "缺少可定位的方法、推导或结果，无法据此成文。"
    return ""


def focused_request(title: str, reason: str, excerpt: str, evidence: PaperEvidence) -> WritingRequest:
    """Send only the paper and the public connection, omitting the private Idea record."""
    url = evidence.source_url
    figures = [url] if _ARXIV_LINK.fullmatch(url) else []
    return WritingRequest(
        title=title, format="feed", full_text_verified=evidence.full_text,
        allow_web_search=False, figure_sources=figures,
        requirements=load_instructions("write-focused-feed") + "\n\n"
        "idea_connection 是从记录核实的关联，已省去私有信息。关联 Idea 的入口由发布端添加。"
        "在正文对应段落用 source_url 原链接标注论文依据。summary 是阅读笔记，原文摘录以 text 为准。",
        materials={
            "idea_connection": reason,
            "source_excerpt": excerpt,
            "evidence": evidence.model_dump(include={
                "text", "summary", "reading_scope", "evidence_depth", "limitations", "source_url",
            }),
        },
    )


def manuscript_gap(manuscript: Manuscript, source_url: str) -> str:
    """Require a usable Chinese article with a reference to the inspected original."""
    if not manuscript.ready_to_publish or manuscript.missing_material.strip():
        return "写作者报告材料不足，未能成文。"
    if not re.search(r"[\u3400-\u9fff]", manuscript.content):
        return "没有可发布的中文正文。"
    original = _ARXIV_LINK.fullmatch(source_url)
    for link in _CITATION.findall(manuscript.content):
        if link.partition("#")[0] == source_url.partition("#")[0]:
            return ""
        cited = _ARXIV_LINK.fullmatch(link)
        if (original and cited and original[1] == cited[1]
                and (not original[2] or original[2] == cited[2])):
            return ""
    return "正文未标注已核验的原文链接。"
