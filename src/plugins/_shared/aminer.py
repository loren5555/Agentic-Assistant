"""Authenticated AMiner Open Platform transport shared by research and discovery."""

import httpx


class AMinerResponseError(ValueError):
    """A platform rejection, carrying only the numeric business code."""

    def __init__(self, path: str, code: int | None) -> None:
        super().__init__(path, code)
        self.platform_code = code

    def __str__(self) -> str:
        return f"AMiner {self.args[0]} returned an unsuccessful response (code={self.platform_code})"


def configured_key(options) -> str:
    """Read the optional platform token from the active local configuration."""
    value = options.get("api_key")
    return value.strip() if isinstance(value, str) else ""


async def post(path: str, payload: dict, *, api_key: str, timeout: float, headers=None):
    if not api_key:
        raise RuntimeError("Configure aminer.api_key in the local configuration")
    async with httpx.AsyncClient(timeout=timeout) as client:
        response = await client.post(
            "https://datacenter.aminer.cn/gateway/open_platform/api/" + path,
            headers={"Authorization": api_key, **(headers or {})}, json=payload,
        )
        response.raise_for_status()
        body = response.json()
    if not isinstance(body, dict) or body.get("success") is False or body.get("code") not in (200, "200"):
        raw = str(body.get("code")) if isinstance(body, dict) else ""
        code = int(raw) if raw.isascii() and raw.isdecimal() and len(raw) <= 9 else None
        raise AMinerResponseError(path, code)
    return body["data"]
