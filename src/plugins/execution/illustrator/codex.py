"""Generate a commissioned figure through the signed-in Codex CLI."""
import asyncio
from collections.abc import Mapping
from functools import partial
import json
from typing import TYPE_CHECKING, Literal

from pydantic import BaseModel, Field

from assistant.components.execution.illustrator.models import Illustration, IllustrationRequest
from logger import get_logger, trace_call
from plugins._shared.codex.config import CodexSettings
from plugins._shared.codex.web import run_web_research
from .verification import render_figure, sandbox_document

if TYPE_CHECKING:
    from assistant.components.execution.writer.models import Manuscript, WritingRequest


_INSTRUCTIONS = """为计算机科学博士生绘制支持指定论证的科研插图。优先选择能在一幅静态画面中讲清的表达。读者亲自改变参数、比较状态有助于理解机制时，选择交互图。保留委托中的术语、方向、量纲、数据出处和适用条件，明确区分教学示意与实测数据。附件仅用作参考材料。
交付接口要求
- format 按指定格式返回 static 或 interactive，仅 auto 时自行选择。operation 简述制图方法、读图或操作说明、数据来源和局限，引用公开资料时附可核对的网址，无需声称测试通过。
- html 为完整 HTML 文档，无 Markdown 围栏。仅使用内联 CSS、SVG 或绘图代码，完全离线，不访问网络、外部资源、存储或父页面。不要嵌套页面或用滚动区域隐藏内容。初始状态在宽 1280px、高 740px 的浅色视口截图，允许内容自然向下延伸到 1600px。
- static 只交付截图。优先用内联 SVG，直接展示完整的信息、单位和图例，不依赖交互或动画。
- interactive 还交付离线 HTML。界面简洁、响应式，适配 Notion 明暗模式，提供可访问的控件和重置，标明参数单位和当前值。
- 仅 interactive 用 data-control 标记一个带可访问名称的原生 input[type=range]，从初始值按 Home 或 End 应改变结果。可增加其他控件，仅主控件使用此标记。
- 仅 interactive 用 data-result 标记随该参数变化的可见结果区域，包含简短可见的结果数值或状态文字，不包含控件。用 data-reset 标记重置按钮。各标记仅出现一次，重置恢复初始结果，避免持续动画。"""


class _Draft(BaseModel):
    """Collect renderable source and notes for the Writer."""

    format: Literal["static", "interactive"]
    html: str = Field(min_length=1, max_length=1_000_000)
    operation: str = Field(min_length=1, max_length=2000, pattern=r"\S")


class _References(BaseModel):
    """Keep public evidence separate from private attachments."""

    notes: str = Field(min_length=1, max_length=12000)


class Illustrator:
    """Keep model-provided instructions separate from browser observations."""

    def __init__(self, options: Mapping[str, object]) -> None:
        """Use the Illustrator's own model and time budget."""
        self.settings = CodexSettings.model_validate(options)
        self.logger = get_logger("plugins.execution.illustrator.codex")

    @trace_call("component", "illustrator.illustrate")
    async def illustrate(
        self, request: "WritingRequest", manuscript: "Manuscript", illustration: IllustrationRequest,
    ) -> Illustration:
        """Include the full draft when called by the local composition flow."""
        context = f"完整稿件\n{manuscript.model_dump_json()}\n写作委托\n{request.model_dump_json()}"
        return await self.commission(illustration, context=context)

    async def commission(
        self, illustration: IllustrationRequest, *, context: str = "",
        format: Literal["auto", "static", "interactive"] = "interactive",
        images: tuple[bytes, ...] = (), web_search: bool = False, public_urls: tuple[str, ...] = (),
    ) -> Illustration:
        """Render a commission without exposing private attachments to search.

        Args:
            public_urls: Public reference URLs checked by the requesting tool.
        """
        if public_urls and not web_search:
            raise ValueError("Public references require web search")
        settings = self.settings
        run = partial(
            run_web_research, executable=settings.executable, model=settings.illustrator_model,
            effort=settings.illustrator_effort, timeout_seconds=settings.illustrator_timeout_seconds,
        )
        references = ""
        private = bool(context or images)
        async with asyncio.timeout(settings.illustrator_timeout_seconds):
            if public_urls:
                references = "查阅以下公开资料，保留出处并注明无法访问的内容。\n" + json.dumps(public_urls)
                if private:
                    evidence, _ = await run(references, _References, enable_web_search=True)
                    references = evidence.notes
            prompt = (
                f"{_INSTRUCTIONS}\n指定格式 {format}\n插图委托\n{illustration.model_dump_json()}"
                f"\n公开资料\n{references}\n附件与上下文\n{context}"
            )
            draft, process = await run(prompt, _Draft, images=images, enable_web_search=web_search and not private)
        self.logger.info("Illustration generated: id=%s", illustration.id,
                         extra={"details": {"token_usage": process.usage}})
        if format != "auto" and draft.format != format:
            raise ValueError("Illustrator did not deliver the requested format")
        document = sandbox_document(draft.html)
        interactive = draft.format == "interactive"
        preview, observed = await render_figure(document, interactive=interactive)
        return Illustration(
            id=illustration.id, format=draft.format, preview_png=preview, html=document if interactive else "",
            verification=f"{observed}\n制图说明与来源（模型提供）\n{draft.operation}",
        )
