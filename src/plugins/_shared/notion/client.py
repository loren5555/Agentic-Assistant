"""Notion client with bounded retries for transient failures of read requests."""
import time
import httpx
from notion_client import Client as SDKClient
from notion_client.errors import RequestTimeoutError
from logger import get_logger

logger = get_logger("plugins.notion.client")


class Client(SDKClient):
    """Retry reads three times while preserving SDK handling of HTTP errors."""

    def request(self, path, method, *args, **kwargs):
        readable = method.upper() == "GET" or (
            method.upper() == "POST" and (
                path.strip("/") == "search" or
                path.strip("/").endswith("/query") and
                path.strip("/").split("/")[0] in {"databases", "data_sources"}
            )
        )
        attempts = 3 if readable else 1
        for attempt in range(attempts):
            try:
                result = super().request(path, method, *args, **kwargs)
            except (httpx.ConnectError, httpx.TimeoutException, httpx.ReadError,
                    httpx.RemoteProtocolError, RequestTimeoutError):
                if attempt + 1 == attempts:
                    raise
                delay = attempt + 1
                logger.warning("Notion read interrupted; retrying (%s/3) in %ss.",
                               attempt + 2, delay,
                               extra={"details": {"path": path, "method": method}})
                time.sleep(delay)
            else:
                if attempt:
                    logger.debug("Notion read recovered after %s attempts.", attempt + 1)
                return result
