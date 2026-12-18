"""Generate a commissioned figure through the signed-in Codex CLI."""
from collections.abc import Mapping
from typing import TYPE_CHECKING

from pydantic import BaseModel, Field

from assistant.components.execution.illustrator.models import Illustration, IllustrationRequest
from logger import get_logger, trace_call
from plugins._shared.codex.config import CodexSettings
from plugins._shared.codex.web import run_web_research
from .verification import sandbox_document, verify_interaction

if TYPE_CHECKING:
    from assistant.components.execution.writer.models import Manuscript, WritingRequest


_INSTRUCTIONS = """为 CS 博士生制作一幅服务于指定论证的自包含 HTML 交互插图。以委托和所附资料为依据，准确实现公式、范围和预期观察，清楚标示示意数据与真实实验数据，给出参数单位和当前值。界面简洁、响应式，适配 Notion 明暗模式，提供可访问的控件和重置。所有 CSS 和 JS 内联，完全离线，不访问网络、外部资源、存储或父页面。返回完整 HTML 与实际操作说明。
交付接口要求
- html 为完整文档，无 Markdown 围栏。操作说明写入操作字段 operation，无需声称测试通过。
- 用 data-control 标记一个带可访问名称的原生 input[type=range]，从初始值按 Home 或 End 应改变结果。可增加其他控件，仅主控件使用此标记。
- 用 data-result 标记随该参数变化的可见结果区域，包含简短可见的结果数值或状态文字，不包含控件。用 data-reset 标记重置按钮。
- 各标记仅出现一次，重置恢复初始结果，避免持续动画。下文为委托和资料。"""


class _Draft(BaseModel):
    html: str = Field(min_length=1, max_length=1_000_000)
    operation: str = Field(min_length=1)


class Illustrator:
    """Keep model-provided instructions separate from browser observations."""

    def __init__(self, options: Mapping[str, object]) -> None:
        self.settings = CodexSettings.model_validate(options)
        self.logger = get_logger("plugins.execution.illustrator.codex")

    @trace_call("component", "illustrator.illustrate")
    async def illustrate(
        self, request: "WritingRequest", manuscript: "Manuscript", illustration: IllustrationRequest,
    ) -> Illustration:
        """Include the full draft when called by the local composition flow."""
        context = f"\n完整稿件\n{manuscript.model_dump_json()}\n写作委托\n{request.model_dump_json()}"
        return await self.commission(illustration, context=context)

    async def commission(self, illustration: IllustrationRequest, *, context: str = "") -> Illustration:
        """Render and exercise a self-contained commission, independently of the article."""
        settings = self.settings
        prompt = f"{_INSTRUCTIONS}\n插图委托\n{illustration.model_dump_json()}{context}"
        draft, process = await run_web_research(
            prompt, _Draft, executable=settings.executable, model=settings.illustrator_model,
            effort=settings.illustrator_effort, timeout_seconds=settings.illustrator_timeout_seconds,
            enable_web_search=False,
        )
        self.logger.info("Illustration generated: id=%s", illustration.id,
                         extra={"details": {"token_usage": process.usage}})
        document = sandbox_document(draft.html)
        observed = await verify_interaction(document)
        return Illustration(id=illustration.id, html=document,
                            verification=f"{observed}\n操作说明（模型提供）\n{draft.operation}")
