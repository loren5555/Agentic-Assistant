"""Validate the short phrases allowed to leave the focused recommender."""

import re
import unicodedata

from assistant.components.recommendations.focused import (
    FocusedIdeaContext, FocusedSearchGroup, MAX_FOCUSED_QUERIES, MAX_QUERY_TERMS,
)


_LABEL = re.compile(
    r"(?im)^\s*(?:[-*#]+\s*)?(?:private\s+|internal\s+)?"
    r"(?:project(?:\s+name)?|codename|dataset(?:\s+name)?|experiment\s+name|author|owner|researcher|collaborators?|"
    r"项目(?:名称|代号)|内部代号|作者|研究者|负责人|合作者)\s*[:：]\s*([^\n]+)"
)
_MENTION = re.compile(
    r"(?i:\b(?:internal project|private project|internal dataset|private dataset|codename|project named|"
    r"project called)\s+)[\"'`“‘]*(?P<name>[\w-]+)|"
    r"(?<![\w@])@(?P<handle>[\w-]+)"
)
_NAMED_PERSON = re.compile(
    r"\b[A-Z][a-z]+(?:[ \t]+[A-Z][a-z]+){0,3}"
    r"(?=[ \t]+(?:said|asked|reported|suggested|noted|observed|compared|tested|recorded)\b)|"
    r"(?:(?<=\bwith )|(?<=\bby ))[A-Z][a-z]+[ \t]+[A-Z][a-z]+\b"
)
_IDENTIFIER = re.compile(r"\b[a-zA-Z]+[a-z][A-Z][a-zA-Z]*\b")
_RUN_ID = re.compile(r"(?i)\b(?:run|job|experiment|id)\s*[:#]?\s*([a-z]+[-_]?[0-9][\w-]*)\b")
_PROJECT_TITLE = re.compile(
    r"(?i)^(?:(?:private|internal)\s+)?(?:project|codename|项目|内部项目)\s+([^:\n]+)\s*:"
)
_NAMED_SEQUENCE = re.compile(r"\b[A-Z][a-z]+(?:[ \t]+[A-Z][a-z]+){1,2}\b")
_UNDERSCORE_ID = re.compile(r"\b[A-Za-z0-9]+(?:_[A-Za-z0-9]+)+\b")
_WORD = re.compile(r"[^\W\d_]+")
_CJK = re.compile(r"[\u3400-\u9fff]")
_PROSE = re.compile(
    r"\b(?:we|our|ours|you|my|mine|this|these|those|they|observed|suggested|showed)\b|"
    r"^(?:我们|我方|本组|我在|我的|本次实验)|"
    r"(?:我们的实验|实验记录中).{0,12}(?:发现|观察到|注意到|结果显示|初步发现)"
)


def public_search_phrase(value: str) -> str:
    """Admit short keyword phrases without URLs, identifiers, or numeric claims."""
    value = unicodedata.normalize("NFKC", value)
    if any(char.isspace() and char not in {" ", "\t"} for char in value):
        return ""
    phrase = " ".join(value.split()).strip()
    if not (2 <= len(phrase) <= 100 and 1 <= len(phrase.replace("-", " ").split()) <= 8):
        return ""
    if not all(part.isalpha() for word in phrase.split() for part in word.split("-")):
        return ""
    return phrase.casefold()


def _private_words(context: FocusedIdeaContext) -> set[str]:
    """Block recognizable local names and labels, independent of the model output."""
    text = "\n".join((context.idea.title, context.notes, *context.research_fields.values()))
    text = unicodedata.normalize("NFKC", text)
    values = [*_LABEL.findall(text), *_IDENTIFIER.findall(text), *_RUN_ID.findall(text)]
    values.extend(_PROJECT_TITLE.findall(unicodedata.normalize("NFKC", context.idea.title.strip())))
    values.extend(match[0] for match in _NAMED_PERSON.finditer(text))
    values.extend(match["name"] or match["handle"] for match in _MENTION.finditer(text))
    return {word.casefold() for value in values for word in _WORD.findall(value)}


def query_key(phrases: tuple[str, ...]) -> tuple[str, ...]:
    """Recognize reordered or hyphenated variants of the same keyword group."""
    return tuple(sorted(set(" ".join(phrases).replace("-", " ").split())))


def public_search_group(terms: list[str] | tuple[str, ...]) -> tuple[str, ...]:
    """Normalize and bound one outbound group without partially adopting invalid terms."""
    if not 1 <= len(terms) <= MAX_QUERY_TERMS:
        return ()
    phrases = tuple(dict.fromkeys(public_search_phrase(term) for term in terms))
    return phrases if "" not in phrases and len(query_key(phrases)) <= 12 else ()


def _copied_lines(notes: tuple[str, ...]) -> set[str]:
    copied = set()
    for note in notes:
        for line in note.splitlines():
            stripped = line.strip(" #*-\t`")
            phrase = public_search_phrase(stripped.rstrip("。！？.!?"))
            if phrase and (len(query_key((phrase,))) >= 4
                           or (_CJK.search(phrase) and stripped.endswith(("。", "！", "？", ".", "!", "?")))):
                copied.add(phrase)
    return copied


def _copied_project_text(context: FocusedIdeaContext, text: str) -> bool:
    """Keep even short linked card excerpts out of public keywords and Writer briefs."""
    output = unicodedata.normalize("NFKC", text).casefold()
    for field, value in context.research_fields.items():
        if field.startswith("project "):
            for line in value.splitlines():
                private = unicodedata.normalize("NFKC", " ".join(line.split())).casefold().strip("。！？.!? ")
                if private and private in output:
                    return True
    return False


def focused_queries(
    context: FocusedIdeaContext, generated: list[FocusedSearchGroup],
) -> list[tuple[str, ...]]:
    """Keep an explicit seed first, then safe and distinct generated groups."""
    blocked = _private_words(context)
    title = public_search_phrase(context.idea.title)
    notes = (context.notes, *context.research_fields.values())
    copied_lines = _copied_lines(notes)
    text = "\n".join(notes)
    private_phrases = [
        set(words) for pattern in (_NAMED_SEQUENCE, _UNDERSCORE_ID) for match in pattern.finditer(text)
        if len(words := _WORD.findall(match[0].casefold())) >= 2
    ]
    queries: dict[tuple[str, ...], tuple[str, ...]] = {}
    seed = public_search_phrase(context.public_topic)
    if seed and seed not in copied_lines and not _PROSE.search(seed) and not _copied_project_text(context, seed):
        key = query_key((seed,))
        if not blocked.intersection(key) and not any(phrase.issubset(key) for phrase in private_phrases):
            queries[key] = (seed,)
    for group in generated:
        phrases = public_search_group(group.terms)
        key = query_key(phrases)
        if (not phrases or blocked.intersection(key) or any(phrase.issubset(key) for phrase in private_phrases)
                or _copied_project_text(context, " ".join(phrases))
                or any(phrase in copied_lines or _PROSE.search(phrase) for phrase in phrases)
                or any(_IDENTIFIER.search(term) for term in group.terms)):
            continue
        if title and query_key((title,)) == key:
            continue
        queries.setdefault(key, phrases)
        if len(queries) == MAX_FOCUSED_QUERIES:
            break
    return list(queries.values())


def public_assessment(context: FocusedIdeaContext, reason: str, anchor: str) -> bool:
    """Keep private names, research quotations and identifiers out of the Writer brief."""
    text = unicodedata.normalize("NFKC", reason).casefold()
    if (not text or _copied_project_text(context, text) or re.search(r"https?://|@|[0-9a-f-]{32,}", text)
            or (context.idea.page_id and context.idea.page_id.casefold() in text)):
        return False
    record = (context.idea.title, context.notes, *context.research_fields.values())
    private = " ".join(unicodedata.normalize("NFKC", " ".join(record)).casefold().split())
    measurements = re.compile(r"(?<![\d.])(?:\d+\.\d+%?|\d+%|\d{3,})(?![\d.])")
    if set(measurements.findall(text)) & set(measurements.findall(private)):
        return False
    for word in _private_words(context):
        if (_CJK.search(word) and word in text) or re.search(rf"(?<![a-z]){re.escape(word)}(?![a-z])", text):
            return False
    for value in (context.idea.title, anchor, *_copied_lines(record)):
        phrase = unicodedata.normalize("NFKC", value).casefold().strip()
        if len(phrase) >= 8 and phrase in text:
            return False
    return True
