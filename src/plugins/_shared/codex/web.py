"""Run structured public-web research through the subscription-backed Codex CLI.

Input origin:
    A capability supplies its research prompt, output schema and invocation settings.
Output destination:
    The capability receives a validated result and the original CLI event trace.
Responsibility:
    Own subprocess lifetime, isolated files, live search and telemetry collection.
    Discovery and evidence interpretation remain with the calling capability.
"""

from collections.abc import Callable
from contextlib import suppress
from pathlib import Path
from tempfile import TemporaryDirectory
import asyncio
import json
import os
import signal

from pydantic import BaseModel

from assistant.runtime.invocations import invocation, observation
from assistant.runtime.records import ExecutionProcess
from plugins._shared.codex.observe import cli_events, cli_started
from plugins._shared.codex.process import read_process


class CodexResearchError(RuntimeError):
    """Preserve diagnostic events when Codex fails before producing a result."""

    def __init__(self, message: str, process: ExecutionProcess | None = None) -> None:
        """Attach the observed trace without using it to decide CLI success.

        Args:
            message: Exit, schema or result-file failure description.
            process: JSON events emitted before the invocation failed.
        """
        super().__init__(message)
        self.process = process


def research_schema(output_type: type[BaseModel]) -> dict:
    """Make model-default fields explicit in Codex's strict output contract.

    Args:
        output_type: Business model; runtime-only fields are excluded by its schema.

    Returns:
        JSON schema with every object property required. Empty/unknown values
        remain represented by their original types rather than omitted keys.
    """
    schema = output_type.model_json_schema()

    def require_properties(node: object) -> None:
        """Visit nested definitions and make each result object closed."""
        if isinstance(node, dict):
            if node.get("type") == "object" and "properties" in node:
                node["additionalProperties"] = False
                node["required"] = list(node["properties"])
            node.pop("default", None)
            for value in node.values():
                require_properties(value)
        elif isinstance(node, list):
            for value in node:
                require_properties(value)

    require_properties(schema)
    return schema


async def run_web_research[T: BaseModel](
    prompt: str, output_type: type[T], *, executable: str, model: str | None,
    effort: str | None, timeout_seconds: float,
    mcp_servers: dict[str, dict] | None = None,
    extra_environment: dict[str, str] | None = None,
    enable_web_search: bool = True,
    private_context: bool = False,
    images: tuple[bytes, ...] = (),
    validate_result: Callable[[T], None] | None = None,
) -> tuple[T, ExecutionProcess]:
    """Run one isolated research turn and validate its result file.

    Args:
        prompt: Capability instructions followed by research material.
        output_type: Pydantic model describing the business result.
        executable: Codex executable name or path.
        model: Explicit model, or the CLI default.
        effort: Explicit reasoning effort, or the model default.
        timeout_seconds: Deadline including tool use and final output.
        private_context: Record status and usage without prompt, tool or result payloads.
        images: Validated PNG references for this invocation only.
        validate_result: Check task-specific evidence before reporting invocation success.

    Returns:
        Structured business result and optional stdout telemetry.
    """
    environment = os.environ.copy()
    environment.pop("OPENAI_API_KEY", None)
    environment.pop("CODEX_API_KEY", None)
    environment.update(extra_environment or {})

    with TemporaryDirectory(prefix="assistant-research-") as directory:
        workspace = Path(directory)
        schema_path = workspace / "schema.json"
        result_path = workspace / "result.json"
        schema = research_schema(output_type)
        schema_path.write_text(json.dumps(schema), encoding="utf-8")
        command = [
            executable, "exec", "--ignore-user-config", "--ignore-rules",
            "--strict-config", "--ephemeral", "--skip-git-repo-check",
            "--sandbox=read-only", "--json", f"--output-schema={schema_path}",
            f"--output-last-message={result_path}",
            "-c", "forced_login_method='chatgpt'",
            "-c", "model_provider='openai'",
            "-c", "web_search='live'" if enable_web_search else "web_search='disabled'",
            "-c", "project_doc_max_bytes=0",
        ]
        if model:
            command.extend(["--model", model])
        if effort:
            command.extend(["-c", f"model_reasoning_effort={json.dumps(effort)}"])
        for index, image in enumerate(images):
            path = workspace / f"reference-{index}.png"
            path.write_bytes(image)
            command.extend(["--image", str(path)])
        for name, options in (mcp_servers or {}).items():
            for key, value in options.items():
                encoded = str(value).lower() if isinstance(value, bool) else json.dumps(value)
                command.extend(["-c", f"mcp_servers.{name}.{key}={encoded}"])
        # Keep model-default code-mode transport for hosted search, but no local
        # execution, private integrations or unrelated agent capabilities.
        for feature in (
            "shell_tool", "apps", "plugins", "hooks", "browser_use",
            "computer_use", "image_generation", "multi_agent", "view_image",
        ):
            command.extend(["-c", f"features.{feature}=false"])
        if not enable_web_search:
            command.extend(["-c", "features.code_mode=false"])
        command.append("-")

        trace = invocation("codex")
        if trace is not None:
            with observation():
                cli_started(trace, prompt="[private]" if private_context else prompt, model=model, schema=schema,
                            tool_configuration={"web_search": "live" if enable_web_search else "disabled",
                                                "mcp_servers": list(mcp_servers or {}),
                                                "mcp_tools": {name: options.get("enabled_tools", [])
                                                              for name, options in (mcp_servers or {}).items()}})
        # A tool can itself run a model. Include descendants in cancellation
        # without placing nested, tool-free invocations in separate groups.
        process_group = bool(mcp_servers) and os.name == "posix"
        try:
            process = await asyncio.create_subprocess_exec(
                *command, cwd=workspace, env=environment,
                stdin=asyncio.subprocess.PIPE, stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.PIPE, start_new_session=process_group,
            )
            communication = asyncio.create_task(process.communicate(prompt.encode()))
            try:
                stdout, stderr = await asyncio.wait_for(
                    asyncio.shield(communication), timeout=timeout_seconds,
                )
            except (TimeoutError, asyncio.CancelledError):
                with suppress(ProcessLookupError):
                    if process_group:
                        os.killpg(process.pid, signal.SIGTERM)
                    elif process.returncode is None:
                        process.terminate()
                try:
                    stdout, _ = await asyncio.wait_for(asyncio.shield(communication), timeout=5)
                except TimeoutError:
                    with suppress(ProcessLookupError):
                        if process_group:
                            os.killpg(process.pid, signal.SIGKILL)
                        elif process.returncode is None:
                            process.kill()
                    stdout, _ = await communication
                if trace is not None and not private_context:
                    with observation():
                        cli_events(trace, read_process(stdout.decode(errors="replace"), model=model))
                raise

            telemetry = read_process(stdout.decode(errors="replace"), model=model)
            if trace is not None:
                with observation():
                    if private_context:
                        trace.usage = {key: value for key, value in telemetry.usage.items() if isinstance(value, int)}
                        trace.detail["coverage"].update(input="private", model_output="private", tool_calls="private")
                    else:
                        cli_events(trace, telemetry)
            if process.returncode != 0:
                detail = stderr.decode(errors="replace").strip()
                if not detail:
                    errors = [event for event in telemetry.events if event.get("type") in {"error", "turn.failed"}]
                    detail = json.dumps(errors[-1], ensure_ascii=False) if errors else "No stderr diagnostic; see recorded CLI events"
                raise CodexResearchError(f"Codex exited with code {process.returncode}: {detail}", telemetry)
            try:
                raw_result = result_path.read_text(encoding="utf-8")
                if trace is not None and not private_context:
                    with observation():
                        trace.detail["model_output"] = trace.bounded(raw_result)
                        trace.detail["coverage"]["model_output"] = "cli_result_file"
                result = output_type.model_validate_json(raw_result)
            except (OSError, ValueError) as error:
                raise CodexResearchError(f"Codex result could not be read: {error}", telemetry) from error
            if validate_result is not None:
                validate_result(result)
        except BaseException as error:
            if trace is not None:
                with observation():
                    if private_context and not isinstance(error, (TimeoutError, asyncio.CancelledError)):
                        trace.finish(error=CodexResearchError(type(error).__name__))
                    else:
                        trace.finish(error=error)
            raise
        if trace is not None:
            with observation():
                trace.finish(result=None if private_context else result)
        return result, telemetry
