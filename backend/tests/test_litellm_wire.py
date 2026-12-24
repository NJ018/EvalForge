"""Offline conformance of the locked LiteLLM release with EvalForge's gateway.

These tests build real provider requests and parse provider-shaped responses. Sockets are
blocked and the HTTP client is replaced, so nothing leaves the process. They show what EvalForge
sends and how it reads replies. They do not show that a live provider accepts the request.
"""

import asyncio
import json
import os
import socket
import subprocess
import sys
from importlib.util import find_spec
from pathlib import Path
from typing import Any

import pytest
from pydantic import SecretStr

from backend.app.evaluations.grading import Judgment
from backend.app.gateway.base import GatewayError, Message, ModelRequest
from backend.app.gateway.litellm import LiteLLMGateway, load_sdk

# httpx is installed only with LiteLLM, so check for LiteLLM before importing it. Importing
# LiteLLM here would skip the settings load_sdk applies first.
if find_spec("litellm") is None:
    pytest.skip("Install the live extra to check the LiteLLM wire format.", allow_module_level=True)

import httpx  # noqa: E402

KEY = "sk-wire-fixture"


class Provider:
    """Answers LiteLLM's HTTP requests the way each provider's API would."""

    def __init__(self) -> None:
        self.requests: list[tuple[str, dict[str, str], dict[str, Any]]] = []
        self.status = 200
        self.content: Any = "4"
        self.finish = "stop"

    async def answer(self, request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content)
        self.requests.append((str(request.url), dict(request.headers), body))
        headers = {"x-request-id": "req_openai_fixture", "request-id": "req_anthropic_fixture"}
        if self.status != 200:
            error = {"error": {"type": "error", "message": f"Rejected key {KEY}"}}
            return httpx.Response(self.status, json=error, request=request, headers=headers)
        if "anthropic" in str(request.url):
            content: Any
            if body.get("tools"):
                tool = body["tools"][0]["name"]
                content = [
                    {"type": "tool_use", "id": "toolu_1", "name": tool, "input": self.content}
                ]
            else:
                text = self.content if isinstance(self.content, str) else json.dumps(self.content)
                content = [{"type": "text", "text": text}]
            payload = {
                "id": "msg_fixture",
                "type": "message",
                "role": "assistant",
                "model": "claude-reported-snapshot",
                "content": content,
                "stop_reason": "max_tokens" if self.finish == "length" else "end_turn",
                "usage": {"input_tokens": 11, "output_tokens": 2},
            }
        else:
            message: str | None = (
                None
                if self.content is None
                else self.content
                if isinstance(self.content, str)
                else json.dumps(self.content)
            )
            payload = {
                "id": "chatcmpl-fixture",
                "object": "chat.completion",
                "created": 1,
                "model": "gpt-reported-snapshot",
                "choices": [
                    {
                        "index": 0,
                        "message": {"role": "assistant", "content": message},
                        "finish_reason": self.finish,
                    }
                ],
                "usage": {"prompt_tokens": 11, "completion_tokens": 2, "total_tokens": 13},
            }
        return httpx.Response(200, json=payload, request=request, headers=headers)


@pytest.fixture
def provider(monkeypatch: pytest.MonkeyPatch) -> Provider:
    def refuse(*_: Any, **__: Any) -> None:
        raise OSError("Network access is disabled in wire tests.")

    monkeypatch.setattr(socket.socket, "connect", refuse)
    monkeypatch.setattr(socket, "create_connection", refuse)
    fake = Provider()

    async def send(client: httpx.AsyncClient, request: httpx.Request, **_: Any) -> httpx.Response:
        return await fake.answer(request)

    monkeypatch.setattr(httpx.AsyncClient, "send", send)
    return fake


def generate(model_id: str, **options: Any) -> Any:
    request = ModelRequest(
        model_id=model_id,
        messages=[
            Message(role="system", content="Answer briefly."),
            Message(role="user", content="What is 2 + 2?"),
        ],
        max_output_tokens=16,
        **options,
    )
    return asyncio.run(LiteLLMGateway(SecretStr(KEY)).generate(request))


def test_litellm_uses_the_catalogs_bundled_with_the_locked_release(provider: Provider) -> None:
    asyncio.run(load_sdk())
    from litellm.litellm_core_utils.get_model_cost_map import get_model_cost_map_source_info

    source = get_model_cost_map_source_info()
    assert (source["source"], source["is_env_forced"], source["url"]) == ("local", True, None)


def test_importing_litellm_does_not_load_a_dotenv_file() -> None:
    # LiteLLM decides this when it is first imported, which has already happened in this
    # process, so the check runs in a fresh interpreter with the network disabled.
    script = """
import asyncio, dotenv, socket

def refuse(*args, **kwargs):
    raise OSError("network disabled")

socket.getaddrinfo = refuse
socket.socket.connect = refuse
calls = []
dotenv.load_dotenv = lambda *args, **kwargs: calls.append(kwargs) or False
from backend.app.gateway.litellm import load_sdk
asyncio.run(load_sdk())
print("dotenv loads:", len(calls))
"""
    env = {name: value for name, value in os.environ.items() if not name.startswith("LITELLM_")}
    result = subprocess.run(
        [sys.executable, "-c", script],
        capture_output=True,
        text=True,
        env=env,
        cwd=Path(__file__).resolve().parents[2],
        timeout=60,
        check=True,
    )
    assert result.stdout.splitlines()[-1] == "dotenv loads: 0"


def test_openai_requests_carry_only_the_frozen_parameters(provider: Provider) -> None:
    result = generate("openai/gpt-4.1-mini")
    [(url, headers, body)] = provider.requests
    assert url == "https://api.openai.com/v1/chat/completions"
    assert body == {
        "model": "gpt-4.1-mini",
        "messages": [
            {"role": "system", "content": "Answer briefly."},
            {"role": "user", "content": "What is 2 + 2?"},
        ],
        "max_completion_tokens": 16,
    }
    assert headers["authorization"] == f"Bearer {KEY}"
    assert result.model_id == "gpt-reported-snapshot"
    assert (result.text, result.input_tokens, result.output_tokens) == ("4", 11, 2)
    assert (result.request_id, result.finish_reason) == ("req_openai_fixture", "stop")
    assert result.latency_ms is not None


def test_anthropic_requests_move_the_system_prompt_and_keep_the_provider_request_id(
    provider: Provider,
) -> None:
    result = generate("anthropic/claude-haiku-4-5")
    [(url, headers, body)] = provider.requests
    assert url == "https://api.anthropic.com/v1/messages"
    assert body == {
        "model": "claude-haiku-4-5",
        "system": [{"type": "text", "text": "Answer briefly."}],
        "messages": [{"role": "user", "content": [{"type": "text", "text": "What is 2 + 2?"}]}],
        "max_tokens": 16,
    }
    assert headers["x-api-key"] == KEY
    assert result.model_id == "claude-reported-snapshot"
    assert (result.text, result.input_tokens, result.output_tokens) == ("4", 11, 2)
    # LiteLLM discards msg_fixture. The request-id header is what Anthropic issued.
    assert result.request_id == "req_anthropic_fixture"


@pytest.mark.parametrize(
    ("model_id", "mechanism"),
    [
        ("openai/gpt-4.1-mini", "response_format"),
        # Models in the bundled catalog get Anthropic's native structured output.
        ("anthropic/claude-haiku-4-5", "output_format"),
        # Others get a forced tool call, whose input LiteLLM returns as the message text.
        ("anthropic/claude-unlisted-fixture", "tools"),
    ],
)
def test_structured_output_reaches_each_provider_and_parses(
    provider: Provider, model_id: str, mechanism: str
) -> None:
    provider.content = {"status": "graded", "score": 1, "reason": "Matches.", "evidence": "4"}
    result = generate(model_id, response_format=Judgment)
    _, _, body = provider.requests[0]
    assert mechanism in body
    schema = {
        "response_format": lambda: body["response_format"]["json_schema"]["schema"],
        "output_format": lambda: body["output_format"]["schema"],
        "tools": lambda: body["tools"][0]["input_schema"],
    }[mechanism]()
    assert schema["required"] == ["status", "score", "reason", "evidence"]
    assert schema["additionalProperties"] is False
    if mechanism == "response_format":
        assert body["response_format"]["json_schema"]["strict"] is True
    judgment = Judgment.model_validate_json(result.text)
    assert (judgment.status, judgment.score) == ("graded", 1.0)


@pytest.mark.parametrize("model_id", ["openai/gpt-4.1-mini", "anthropic/claude-haiku-4-5"])
def test_output_cut_off_at_the_limit_is_reported_as_length(
    provider: Provider, model_id: str
) -> None:
    provider.content, provider.finish = ("partial" if "anthropic" in model_id else None), "length"
    result = generate(model_id)
    assert result.finish_reason == "length"


@pytest.mark.parametrize(
    ("model_id", "status", "code", "reported", "error_type"),
    [
        ("openai/gpt-4.1-mini", 401, "provider_error", 401, "AuthenticationError"),
        ("openai/gpt-4.1-mini", 404, "provider_error", 404, "NotFoundError"),
        ("openai/gpt-4.1-mini", 429, "provider_transient", 429, "RateLimitError"),
        ("anthropic/claude-haiku-4-5", 400, "provider_error", 400, "BadRequestError"),
        # LiteLLM reports Anthropic's overloaded status as a server error.
        ("anthropic/claude-haiku-4-5", 529, "provider_transient", 500, "InternalServerError"),
    ],
)
def test_provider_failures_keep_their_status_without_provider_text(
    provider: Provider,
    capsys: pytest.CaptureFixture[str],
    model_id: str,
    status: int,
    code: str,
    reported: int,
    error_type: str,
) -> None:
    provider.status = status
    with pytest.raises(GatewayError) as exc:
        generate(model_id)
    # LiteLLM prints a feedback banner on failures unless it is suppressed, which would
    # land between JSON log lines on standard output.
    assert capsys.readouterr().out == ""
    assert (exc.value.code, exc.value.status_code, exc.value.error_type) == (
        code,
        reported,
        error_type,
    )
    assert KEY not in str(exc.value)
    assert len(provider.requests) == 1
