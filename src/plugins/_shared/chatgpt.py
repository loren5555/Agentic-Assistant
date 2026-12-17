"""Sign in with ChatGPT for one local Agentic Assistant installation."""

import asyncio
import fcntl
import json
import os
import tempfile
import webbrowser
from contextlib import asynccontextmanager
from dataclasses import asdict
from pathlib import Path
from urllib.parse import parse_qs, urlsplit
from uuid import uuid4

import jwt
from pydantic_ai.models import Model, infer_model
from pydantic_ai.models.openai import OpenAIResponsesModel
from pydantic_ai.providers.openai_chatgpt import (
    CredentialsRefreshError,
    OpenAIChatGPTCredentials,
    OpenAIChatGPTOAuthFlow,
    OpenAIChatGPTProvider,
)

_DIRECTORY = Path.home() / ".local/share/agentic-assistant/chatgpt"
_ISSUER = "https://auth.openai.com"


class ChatGPTAuthError(RuntimeError):
    """Safe to display without exposing OAuth parameters or credentials."""


def is_chatgpt_model(name: str) -> bool:
    return name.startswith(("openai-chatgpt:", "openai-codex:"))


@asynccontextmanager
async def _locked():
    """Serialize rotating refresh tokens across event loops and worker processes."""
    _DIRECTORY.mkdir(mode=0o700, parents=True, exist_ok=True)
    _DIRECTORY.chmod(0o700)
    with os.fdopen(os.open(_DIRECTORY / "lock", os.O_CREAT | os.O_RDWR, 0o600), "r+") as lock:
        while True:
            try:
                fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
                break
            except BlockingIOError:
                await asyncio.sleep(0.1)
        yield


def _read() -> dict:
    try:
        return json.loads((_DIRECTORY / "session.json").read_text(encoding="utf-8"))
    except FileNotFoundError:
        return {}


def _save(session: dict) -> None:
    with tempfile.TemporaryDirectory(dir=_DIRECTORY) as staging:
        path = Path(staging) / "session.json"
        with os.fdopen(os.open(path, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600), "w") as file:
            json.dump(session, file)
            file.flush()
            os.fsync(file.fileno())
        os.replace(path, _DIRECTORY / path.name)


def _credentials() -> OpenAIChatGPTCredentials:
    try:
        session = _read()
        credentials = OpenAIChatGPTCredentials(**session["credentials"])
        if (session["subject"] and credentials.client_id == session["client_id"]
                and credentials.access_token and credentials.refresh_token and credentials.plan_usage_granted):
            return credentials
    except (OSError, ValueError, KeyError, TypeError, AttributeError):
        pass
    raise ChatGPTAuthError("请先运行 agentic-assistant login codex 并允许使用 ChatGPT 套餐。")


def is_connected() -> bool:
    """Local status only. Refresh and revocation are checked on actual use."""
    try:
        _credentials()
        return True
    except ChatGPTAuthError:
        return False


class _CredentialSource:
    async def load(self) -> OpenAIChatGPTCredentials:
        return _credentials()

    async def save(self, credentials: OpenAIChatGPTCredentials) -> None:
        _save({**_read(), "credentials": asdict(credentials)})


class _PlanProvider(OpenAIChatGPTProvider):
    async def _refresh_locked(self) -> None:
        # The SDK's own lock is per provider. Lock the whole re-read/grant/save
        # transaction since each worker can construct a separate provider.
        async with _locked():
            try:
                await super()._refresh_locked()
            except ChatGPTAuthError:
                raise
            except CredentialsRefreshError as error:
                # The SDK marks rejected refresh grants separately from transient
                # server errors but exposes the distinction only in this suffix.
                if str(error).endswith("; the grant was rejected, rerun the authorization flow"):
                    session = _read()
                    session.pop("credentials", None)
                    _save(session)
                    raise ChatGPTAuthError("授权已失效，请运行 agentic-assistant login codex。") from None
                raise ChatGPTAuthError("ChatGPT 暂时无法刷新授权，请稍后重试。") from None
            except Exception:
                raise ChatGPTAuthError("ChatGPT 授权刷新失败，请检查网络和本地存储。") from None


def resolve_model(model: str) -> Model:
    if not is_chatgpt_model(model):
        return infer_model(model)
    provider = _PlanProvider(credential_source=_CredentialSource(), base_url="https://api.openai.com/v1")
    return OpenAIResponsesModel(model.split(":", 1)[1], provider=provider)


def _verify_identity(credentials: OpenAIChatGPTCredentials, nonce: str) -> str:
    token = credentials.id_token
    if not token:
        raise ChatGPTAuthError("ChatGPT 未返回身份令牌。")
    key = jwt.PyJWKClient(f"{_ISSUER}/.well-known/jwks.json", timeout=10).get_signing_key_from_jwt(token)
    claims = jwt.decode(
        token, key.key, algorithms=["RS256"], issuer=_ISSUER, audience=credentials.client_id,
        options={"require": ["exp", "sub", "nonce"]},
    )
    if claims["nonce"] != nonce or not claims["sub"]:
        raise ChatGPTAuthError("ChatGPT 身份验证失败，请重新登录。")
    return claims["sub"]


async def _authorize(session: dict) -> tuple[OpenAIChatGPTCredentials, str]:
    # Bind an available loopback port before opening the browser. Capture the
    # issued registration before the single-use code can fail during exchange.
    callback = asyncio.get_running_loop().create_future()

    async def receive(reader: asyncio.StreamReader, writer: asyncio.StreamWriter):
        try:
            line = await asyncio.wait_for(reader.readline(), 5)
            method, target, _ = line.decode("ascii").split()
            url = urlsplit(target)
            params = parse_qs(url.query, max_num_fields=32)
            if (method == "GET" and url.path == "/auth/callback"
                    and params.get("state") == [flow.state] and not callback.done()):
                callback.set_result(params)
            writer.write(b"HTTP/1.0 200 OK\r\nCache-Control: no-store\r\n\r\nReturn to the terminal.")
            await writer.drain()
        except (ValueError, OSError, TimeoutError):
            pass
        finally:
            writer.close()

    async with await asyncio.start_server(receive, "127.0.0.1", 0, start_serving=False) as server:
        port = server.sockets[0].getsockname()[1]
        flow = OpenAIChatGPTOAuthFlow(
            app_name="Agentic Assistant", host_id=session["host_id"], client_id=session.get("client_id"),
            redirect_uri=f"http://127.0.0.1:{port}/auth/callback",
        )
        await server.start_serving()
        # Never print an id_token_hint or other previous credentials.
        url = flow.authorization_url(extra_params={"prompt": "consent"} if flow.client_id else None)
        print(f"请在本机浏览器中登录并授权使用 ChatGPT 套餐。若浏览器未打开，请访问\n{url}", flush=True)
        try:
            await asyncio.to_thread(webbrowser.open, url)
        except (OSError, webbrowser.Error):
            pass
        params = await asyncio.wait_for(callback, 300)

    if "error" in params or len(params.get("code", [])) != 1:
        raise ChatGPTAuthError("ChatGPT 授权未完成。")
    clients = params.get("client_id", [flow.client_id])
    client = clients[0]
    if (len(clients) != 1 or not client or client == "dynamic_agent_client"
            or flow.client_id and client != flow.client_id):
        raise ChatGPTAuthError("ChatGPT 返回的应用注册信息无效。")
    if not flow.client_id:
        session["client_id"] = client
        _save(session)
    credentials = await flow.exchange_code(params["code"][0], client_id=client)
    subject = await asyncio.to_thread(_verify_identity, credentials, flow.nonce)
    return credentials, subject


async def login() -> None:
    """Authorize this local installation without reading Codex or API credentials."""
    try:
        async with _locked():
            session = _read()
            if not session:
                session = {"host_id": uuid4().urn}
                _save(session)
            credentials, subject = await _authorize(session)
            if subject != session.get("subject", subject):
                raise ChatGPTAuthError("ChatGPT 账号与原有授权不一致，请使用原账号。")
            _save({**session, "subject": subject, "credentials": asdict(credentials)})
            if not credentials.plan_usage_granted:
                raise ChatGPTAuthError("未获准使用 ChatGPT 套餐，请重新登录并授权。")
    except ChatGPTAuthError:
        raise
    except TimeoutError:
        raise ChatGPTAuthError("等待 ChatGPT 登录超时，请重试。") from None
    except Exception:
        raise ChatGPTAuthError("ChatGPT 登录失败，请检查网络、本地存储和账号授权后重试。") from None
