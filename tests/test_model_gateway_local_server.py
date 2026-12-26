import json
import threading
from contextlib import contextmanager
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import pytest

from aether.config.secrets import SecretManager
from aether.config.settings import ModelSettings
from aether.models.capabilities import CapabilityError
from aether.models.gateway import ModelGateway
from aether.tools.protocol import AssistantTurn


@contextmanager
def serve_openai_compatible():
    state = {"requests": [], "reject_tools": False}

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *_args):
            return

        def _send_json(self, status, payload):
            body = json.dumps(payload).encode("utf-8")
            self.send_response(status)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def do_POST(self):
            length = int(self.headers.get("Content-Length", "0"))
            request = json.loads(self.rfile.read(length) or b"{}")
            state["requests"].append(request)

            if state["reject_tools"] and request.get("tools"):
                self._send_json(400, {
                    "error": {
                        "message": "This deployment does not support tools.",
                        "type": "invalid_request_error",
                        "param": "tools",
                        "code": "unsupported_feature",
                    }
                })
                return

            if request.get("stream"):
                self.send_response(200)
                self.send_header("Content-Type", "text/event-stream")
                self.send_header("Cache-Control", "no-cache")
                self.end_headers()
                event = {
                    "id": "local-stream",
                    "object": "chat.completion.chunk",
                    "created": 1,
                    "model": request.get("model", "local-model"),
                    "choices": [{
                        "index": 0,
                        "delta": {"content": "local-stream-ok"},
                        "finish_reason": None,
                    }],
                }
                self.wfile.write(
                    f"data: {json.dumps(event)}\n\n".encode("utf-8")
                )
                self.wfile.write(b"data: [DONE]\n\n")
                self.wfile.flush()
                return

            if request.get("response_format"):
                content = '{"answer":42}'
                tool_calls = None
                finish_reason = "stop"
            elif request.get("tools"):
                content = None
                tool_calls = [{
                    "id": "local-call-1",
                    "type": "function",
                    "function": {"name": "local_tool", "arguments": "{}"},
                }]
                finish_reason = "tool_calls"
            else:
                content = "local-http-ok"
                tool_calls = None
                finish_reason = "stop"

            self._send_json(200, {
                "id": "local-completion",
                "object": "chat.completion",
                "created": 1,
                "model": request.get("model", "local-model"),
                "choices": [{
                    "index": 0,
                    "message": {
                        "role": "assistant",
                        "content": content,
                        "tool_calls": tool_calls,
                    },
                    "finish_reason": finish_reason,
                }],
                "usage": {"prompt_tokens": 1, "completion_tokens": 1, "total_tokens": 2},
            })

    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    host, port = server.server_address
    try:
        yield f"http://{host}:{port}/v1", state
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=2)


def make_gateway(monkeypatch, base_url):
    monkeypatch.setenv("AETHER_ADAPTER", "openai_compatible")
    monkeypatch.delenv("AETHER_PROVIDER", raising=False)
    monkeypatch.delenv("AETHER_API_KEY", raising=False)
    monkeypatch.setenv("AETHER_BASE_URL", base_url)
    monkeypatch.setenv("AETHER_MODEL", "arbitrary/local-model:latest")
    return ModelGateway(
        settings=ModelSettings(),
        secret_manager=SecretManager(env_file=None),
    )


@pytest.mark.asyncio
async def test_local_openai_compatible_endpoint_supports_chat_and_tool_calls(monkeypatch):
    with serve_openai_compatible() as (base_url, state):
        gateway = make_gateway(monkeypatch, base_url)
        try:
            turn = await gateway.generate_turn(
                messages=[{"role": "user", "content": "hello"}],
                tools=[{
                    "name": "local_tool",
                    "description": "A local test tool",
                    "parameters": {"type": "object", "properties": {}},
                }],
            )
            assert isinstance(turn, AssistantTurn)
            assert turn.tool_calls[0].name == "local_tool"
            assert state["requests"][0]["model"] == "arbitrary/local-model:latest"
            assert state["requests"][0]["tools"]
            assert gateway.get_capabilities()["capabilities"]["tool_calling"]["source"] == "runtime_validation"
        finally:
            await gateway.close()


@pytest.mark.asyncio
async def test_local_openai_compatible_endpoint_streams_text(monkeypatch):
    with serve_openai_compatible() as (base_url, _state):
        gateway = make_gateway(monkeypatch, base_url)
        try:
            parts = [
                part async for part in gateway.stream(
                    [{"role": "user", "content": "stream"}]
                )
            ]
            assert "".join(parts) == "local-stream-ok"
            assert gateway.get_capabilities()["capabilities"]["streaming"]["status"] == "supported"
        finally:
            await gateway.close()


@pytest.mark.asyncio
async def test_local_openai_compatible_endpoint_validates_structured_output(monkeypatch):
    with serve_openai_compatible() as (base_url, state):
        gateway = make_gateway(monkeypatch, base_url)
        try:
            result = await gateway.generate_structured(
                messages=[{"role": "user", "content": "json"}],
                schema={
                    "type": "object",
                    "properties": {"answer": {"type": "integer"}},
                    "required": ["answer"],
                    "additionalProperties": False,
                },
                name="local_answer",
            )
            assert result == {"answer": 42}
            assert state["requests"][0]["response_format"]["type"] == "json_schema"
            assert gateway.get_capabilities()["capabilities"]["structured_output"]["source"] == "runtime_validation"
        finally:
            await gateway.close()


@pytest.mark.asyncio
async def test_local_endpoint_capability_rejection_is_reported(monkeypatch):
    with serve_openai_compatible() as (base_url, state):
        state["reject_tools"] = True
        gateway = make_gateway(monkeypatch, base_url)
        try:
            with pytest.raises(CapabilityError, match="rejected a tool-calling request"):
                await gateway.generate_turn(
                    messages=[{"role": "user", "content": "use a tool"}],
                    tools=[{
                        "name": "local_tool",
                        "description": "A local test tool",
                        "parameters": {"type": "object", "properties": {}},
                    }],
                )
        finally:
            await gateway.close()
