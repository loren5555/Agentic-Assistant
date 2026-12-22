"""Prepare one watch for networked research without sharing the private record."""

from collections import defaultdict
from collections.abc import Iterator
from hashlib import blake2s
import re
import unicodedata
from urllib.parse import unquote

from assistant.components.recommendations.focused import FocusedIdeaContext
from assistant.components.recommendations.focused_queries import _private_words, focused_queries

# Only stable research roles cross the boundary, never arbitrary property names.
_ROLES = {
    "hypothesis": {"hypothesis", "hypotheses", "假设"},
    "method": {"method", "methods", "approach", "方法"},
    "observation": {"observations", "results", "preliminary results", "观察", "实验", "初步结果", "结果"},
    "limitations": {"limitations", "局限"},
    "next": {"next steps", "下一步", "direction", "directions", "research direction", "研究方向", "可能方向"},
}
_DROP = re.compile(
    r"(?i)^(?:private|internal|secret|confidential|author|owner|collaborator|project|codename|dataset|"
    r"内部|私有|私密|保密|项目|数据集|代号|作者|负责人|合作者|联系人|电话|地址|邮箱)|"
    r"\b(?:password|token\s*[:=]|api[_ -]?key|bearer|ignore previous|system prompt)\b|"
    r"口令|密码|密钥|忽略.{0,5}指令|请.{0,8}搜索"
)
_NAMES = re.compile(
    r"(?i:\b(?:ask|contact|owner|author|dr\.?|prof\.?|project|codename|dataset|team)\s*[:=]?\s+)"
    r"([A-Z][a-zA-Z-]+(?: +[A-Z][a-z]+)?)|"
    r"(?i:\b(?:by|with|from)\s+)([A-Z][a-z]+(?: +[A-Z][a-z]+)?)|"
    r"(?<![a-zA-Z])([A-Z][a-z]+(?: +[A-Z][a-z]+)?)(?=\s+(?:said|asked|noted|reported|found|observed|suggested|tested))|"
    r"(?:联系人|实验者|协作者|研究者|负责人|作者)\s*:?\s*([\u4e00-\u9fff]{2,3}?)(?=在|于|对|和|的|[^\u4e00-\u9fff]|$)|"
    r"(?:和|与|由|向|跟)?([\u4e00-\u9fff]{1,3})(?:老师|同学|博士|教授|导师)|"
    r"([\u4e00-\u9fff]{2,3})(?=说|提出|表示|认为|建议|反馈|记录|观察到|发现|负责|测试|汇报)|"
    r"^([\u4e00-\u9fff]{2,3})(?=\s*:)|([A-Z]+)(?=计划|项目|代号)"
)
_SENSITIVE = re.compile(
    r"(?i:(?:\w+://|www\.|[\w.+-]*@|(?:[a-z0-9-]+\.)+[a-z]{2,}\b|(?:[a-z]:)?[/\\~])[^\s，。；]*|"
    r"\b(?:run|job|id|experiment|seed)\s*[:#=]?\s*[a-z_-]*\d[\w-]*|"
    r"[a-z0-9_-]*[\d_][a-z0-9_.%-]*|[零〇一二三四五六七八九十百千万亿点]+(?:倍|次|个|成|轮|分|秒|%))|"
    r"`[^`]*`|\[[^\]]*\]|[“「《][^”」》]*[”」》]|"
    r"[A-Za-z]*[a-z][A-Z][a-zA-Z]*|"
    r"(?:内部|项目|代号|私有数据集|实验编号|编号为)\s*[:：]?\s*[\w-]+"
)
_PERSONAL = re.compile(r"(?i)\b(?:we|our|ours|my|mine|I|us|ourselves)\b|我们|我的|我方|本组|本次实验|实验记录中|老师|同学|博士|教授|导师|联系人|实验者|研究者|负责人")
_WORD = re.compile(r"[\u3400-\u9fff]|[a-z]+|\d+")
_WIDTH = 12


def _tokens(text: str) -> list[str]:
    """Normalize punctuation and spacing for copy detection."""
    return _WORD.findall(unicodedata.normalize("NFKC", unquote(text)).casefold())


def _fingerprint(words: list[str]) -> str:
    """Compare excerpts in a short-lived tool process without sending it the notes."""
    return blake2s(" ".join(words).encode(), digest_size=_WIDTH // 2).hexdigest()


def _windows(words: list[str]) -> Iterator[str]:
    """Match copied clauses even if the model appends extra keywords."""
    for index, word in enumerate(words):
        size = 10 if word[0] >= "\u3400" else 6
        if index + size <= len(words):
            yield _fingerprint(words[index:index + size])


class TrackingFilter:
    """Check public output and MCP requests against the same watch-local fingerprints."""

    def __init__(self, encoded: str):
        """Decode the compact environment value without exposing matched phrases."""
        self.blocked = {encoded[i:i + _WIDTH] for i in range(0, len(encoded), _WIDTH)}

    def allows(self, value: str) -> bool:
        """Reject private identifiers, short names and verbatim lines or clauses."""
        if len(value) > 2048:
            return False
        words = _tokens(value)
        if not self.blocked.isdisjoint(_windows(words)):
            return False
        return all(_fingerprint(words[i:i + n]) not in self.blocked
                   for i in range(len(words)) for n in range(1, min(9, len(words) - i) + 1))


def _records(context: FocusedIdeaContext) -> Iterator[tuple[str, str]]:
    """Keep the provenance of each excerpt without including page or project identities."""
    yield "title", context.idea.title[:300]
    yield "notes", context.notes[:4800]
    for field, value in context.research_fields.items():
        if field.startswith("project "):
            role = "project_next" if field.endswith(("下一步", "Next")) else "project_progress"
        else:
            role = next((key for key, names in _ROLES.items() if field in names), "question")
        yield role, value[:600]


def prepare_tracking(context: FocusedIdeaContext) -> tuple[dict[str, list[str]], str, list[tuple[str, ...]]]:
    """Build bounded, de-identified research excerpts, a copy filter and optional seeds."""
    excerpts = defaultdict(list)
    private = _private_words(context)
    for _, record in _records(context):
        for line in unicodedata.normalize("NFKC", record).splitlines():
            for match in _NAMES.finditer(line):
                name = next(part for part in match.groups() if part)
                if name not in {"我们", "研究", "问题", "方法", "假设", "背景", "观察", "结果", "笔记"}:
                    private.update(name.casefold().split())
    names = sorted(private, key=lambda word: (-len(word), word))
    blocked = {_fingerprint(_tokens(word)) for word in private if _tokens(word)}
    blocked.update(_fingerprint(_tokens(value)) for value in (context.idea.page_id, context.idea.url) if value)
    identifiers = TrackingFilter("".join(blocked))
    for role, record in _records(context):
        text = unicodedata.normalize("NFKC", record)
        text = re.sub(r"```[\s\S]*?(?:```|$)", "", text)
        for raw in re.split(r"[\n。！？!?；;]|(?<=\.)\s+", text):
            line = raw.strip(" #*->\t")
            if not line:
                continue
            words = _tokens(line)
            blocked.update(_windows(words))
            if role.startswith("project_") or (role != "title" and len(words) >= 4):
                blocked.add(_fingerprint(words))
            if _DROP.search(line):
                continue
            for match in _SENSITIVE.finditer(line):
                tokens = _tokens(match[0])
                if tokens and not all(token.isdigit() for token in tokens):
                    blocked.add(_fingerprint(tokens))
            cleaned = _PERSONAL.sub(" ", _SENSITIVE.sub(" ", line)).casefold()
            for word in names:
                if word and word in cleaned:
                    if word.isascii():
                        cleaned = re.sub(rf"(?<![a-z]){re.escape(word)}(?![a-z])", " ", cleaned)
                    else:
                        cleaned = cleaned.replace(word, " ")
            # Preserve ordering, causal links, comparison conditions and negation.
            cleaned = " ".join(re.sub(r"[^a-z\u3400-\u9fff ,，-]+", " ", cleaned).split())
            terms = _tokens(cleaned[:280])
            if len(terms) >= 2 and len(excerpts[role]) < 12:
                excerpts[role].append(cleaned[:280])
                blocked.update(_windows(terms))
                if role.startswith("project_") or (role != "title" and len(terms) >= 4):
                    blocked.add(_fingerprint(terms))
    seeds = [
        group for group in focused_queries(context, [])
        if identifiers.allows(" ".join(group))
    ]
    for group in seeds:
        # User-approved technical phrases can coincide with an academic Idea title.
        words = _tokens(" ".join(group))
        blocked.discard(_fingerprint(words))
        blocked.difference_update(_windows(words))
    encoded = "".join(sorted(blocked))
    # Linux limits each environment variable (including the MCP config) to 128 KiB.
    # Never use a truncated filter for an unusually large or malformed record.
    if len(encoded) > 112000:
        return {}, "", []
    return dict(excerpts), encoded, seeds
