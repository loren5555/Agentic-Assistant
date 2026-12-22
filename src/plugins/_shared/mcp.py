"""Bind a task's allowed tools to one short-lived MCP stdio server."""

import json
import os
from pathlib import Path
import sys
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from mcp.server.mcpserver import MCPServer
    from pydantic_ai.mcp import MCPToolset

_MODULE = "plugins._shared.mcp"
_CONFIG = "ASSISTANT_MCP_CONFIG"
_KEY = "ASSISTANT_MCP_AMINER_API_KEY"


def enabled_tools(tools: list[str], options: dict) -> list[str]:
    """Remove unavailable integrations before starting either client."""
    unknown = set(tools) - {"calculate", "search_arxiv", "recommend_aminer", "read_figures", "illustrate"}
    if unknown:
        raise ValueError(f"Unknown MCP tools: {sorted(unknown)}")
    return [name for name in dict.fromkeys(tools)
            if name != "recommend_aminer" or options.get("aminer_api_key")]


def _environment(names: list[str], options: dict) -> dict[str, str]:
    """Forward only the source settings and credentials needed by enabled tools."""
    settings = {}
    if "search_arxiv" in names or "recommend_aminer" in names:
        settings = {k: options[k] for k in ("day", "max_queries", "frontier_days", "arxiv", "privacy_filter") if k in options}
    if "read_figures" in names or "illustrate" in names:
        settings["directory"] = str(options["directory"])
    if "read_figures" in names and "figure_sources" in options:
        settings["figure_sources"] = options["figure_sources"]
    if "illustrate" in names:
        settings["illustrator"] = options["illustrator"]
        settings["web_search"] = options.get("web_search") is True
    env = {_CONFIG: json.dumps({"tools": names, "options": settings})}
    if "recommend_aminer" in names:
        env[_KEY] = options["aminer_api_key"]
    return env


def codex_tools(tools: list[str], options: dict) -> dict:
    """Configure Codex by variable name, keeping all values out of CLI arguments."""
    names = enabled_tools(tools, options)
    if not names:
        return {}
    env = _environment(names, options)
    server = {
        "command": sys.executable, "args": ["-m", _MODULE],
        "env_vars": list(env), "required": True, "enabled_tools": names,
    }
    if "read_figures" in names or "illustrate" in names:
        # Keep the same proxy and CLI installation as the parent, without API keys.
        inherited = ["HTTPS_PROXY", "HTTP_PROXY", "ALL_PROXY", "NO_PROXY"]
        inherited += [key.lower() for key in inherited]
        inherited.append("PLAYWRIGHT_BROWSERS_PATH")
        if "illustrate" in names:
            inherited.append("CODEX_HOME")
            server["tool_timeout_sec"] = options["tool_timeout_sec"]
            # Only the explicitly enabled, private figure commission may run
            # unattended. Keep all other tools and CLI permissions unchanged.
            server["tools.illustrate.approval_mode"] = "approve"
        server["env_vars"].extend(key for key in inherited if key in os.environ)
    return {"mcp_servers": {"research_sources": server}, "extra_environment": env}


def local_toolsets(tools: list[str], options: dict) -> list["MCPToolset"]:
    """Let PydanticAI manage discovery, calls and shutdown for this invocation."""
    names = enabled_tools(tools, options)
    if not names:
        return []

    from fastmcp.client.transports import StdioTransport
    from pydantic_ai.mcp import MCPToolset

    transport = StdioTransport(sys.executable, ["-m", _MODULE], env=_environment(names, options))
    return [MCPToolset(transport, include_instructions=True)]


def build_server(tools: list[str], options: dict) -> "MCPServer":
    """Register only requested tools, keeping source budgets local to this run."""
    from mcp.server.mcpserver import MCPServer
    from mcp.types import ToolAnnotations

    names = enabled_tools(tools, options)
    server = MCPServer(
        "research_sources", log_level="WARNING",
        instructions="Use calculate for numerical arithmetic." if "calculate" in names else None,
    )
    if "calculate" in names:
        from plugins.execution.tools.calculator.local import calculate

        server.tool(annotations=ToolAnnotations(read_only_hint=True, destructive_hint=False))(calculate)
    if "search_arxiv" in names or "recommend_aminer" in names:
        from plugins.recommendations.collector.mcp_server import register_tools

        register_tools(server, names, options)
    if "read_figures" in names:
        from plugins.execution.tools.figures import register_tools

        register_tools(server, Path(options["directory"]), sources=options.get("figure_sources"))
    if "illustrate" in names:
        from plugins.execution.tools.illustrate import register_tools

        register_tools(server, Path(options["directory"]), options["illustrator"],
                       web_search=options.get("web_search") is True)
    return server


if __name__ == "__main__":
    config = json.loads(os.environ.pop(_CONFIG))
    if "recommend_aminer" in config["tools"]:
        config["options"]["aminer_api_key"] = os.environ.pop(_KEY)
    build_server(**config).run(transport="stdio")
