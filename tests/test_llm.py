from __future__ import annotations

import json
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import pytest

from opspilot import cli
from opspilot.direct import run_direct
from opspilot.evaluator import evaluate_run, load_answer
from opspilot.llm import (
    DeepSeekAPIError,
    DeepSeekChatModel,
    DeepSeekConfig,
    DeepSeekConfigError,
)
from opspilot.loop import run_agent
from opspilot.mock_model import RuleBasedMockModel
from opspilot.packs import find_pack
from opspilot.replay import replay_trace

FAKE_KEY = "sk-test-not-real-key"


class MockDeepSeekServer:
    def __init__(self, responses):
        self.responses = list(responses)
        self.requests: list[dict] = []
        owner = self

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, format, *args):  # noqa: A002
                return

            def do_POST(self):
                length = int(self.headers.get("Content-Length", "0"))
                raw = self.rfile.read(length)
                try:
                    body = json.loads(raw.decode("utf-8"))
                except Exception:
                    body = None
                owner.requests.append(
                    {
                        "path": self.path,
                        "authorization": self.headers.get("Authorization"),
                        "content_type": self.headers.get("Content-Type"),
                        "body": body,
                    }
                )
                if owner.responses:
                    item = owner.responses.pop(0)
                    if callable(item):
                        item = item(body)
                    status, payload = item
                else:
                    status, payload = 500, {
                        "error": {"message": "mock server has no scripted response"}
                    }
                data = json.dumps(payload, ensure_ascii=False).encode("utf-8")
                self.send_response(status)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(data)))
                self.end_headers()
                self.wfile.write(data)

        self.httpd = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.thread = threading.Thread(target=self.httpd.serve_forever, daemon=True)

    @property
    def url(self) -> str:
        host, port = self.httpd.server_address[:2]
        return f"http://{host}:{port}"

    def __enter__(self):
        self.thread.start()
        return self

    def __exit__(self, exc_type, exc, tb):
        self.httpd.shutdown()
        self.httpd.server_close()
        self.thread.join(timeout=5)


def _chat_response(content: str, *, model: str = "deepseek-flash", usage=None):
    return (
        200,
        {
            "id": "mock-completion",
            "object": "chat.completion",
            "model": model,
            "choices": [
                {
                    "index": 0,
                    "message": {"role": "assistant", "content": content},
                    "finish_reason": "stop",
                }
            ],
            "usage": usage
            or {
                "prompt_tokens": 100,
                "completion_tokens": 20,
                "total_tokens": 120,
                "prompt_cache_hit_tokens": 0,
                "prompt_cache_miss_tokens": 100,
            },
        },
    )


def _deepseek_config(base_url: str, **overrides):
    defaults = {
        "model": "deepseek-flash",
        "base_url": base_url,
        "timeout_s": 10.0,
        "max_tokens": 512,
        "max_http_retries": 0,
        "retry_delay_s": 0.0,
    }
    defaults.update(overrides)
    return DeepSeekConfig(**defaults)


def test_deepseek_request_shape_and_metadata(monkeypatch):
    monkeypatch.setenv("DEEPSEEK_API_KEY", FAKE_KEY)
    payload = {"action": "final", "report": {"verdict": "no_fault"}}
    with MockDeepSeekServer([_chat_response(json.dumps(payload))]) as server:
        model = DeepSeekChatModel(_deepseek_config(server.url))
        assert FAKE_KEY not in repr(model)
        context = {
            "task": {"question": "测试问题"},
            "available_tools": [{"name": "get_service_status"}],
            "observations": [],
            "remaining_tool_calls": 6,
        }
        raw = model.respond(context)
        assert json.loads(raw) == payload
        assert server.requests[0]["path"] == "/chat/completions"
        assert server.requests[0]["authorization"] == f"Bearer {FAKE_KEY}"
        assert server.requests[0]["content_type"] == "application/json"
        body = server.requests[0]["body"]
        assert body["model"] == "deepseek-flash"
        assert body["response_format"] == {"type": "json_object"}
        assert body["thinking"] == {"type": "disabled"}
        assert body["stream"] is False
        assert body["max_tokens"] == 512
        assert body["messages"][0]["role"] == "system"
        assert "OpsPilot" in body["messages"][0]["content"]
        assert "JSON" in body["messages"][0]["content"]
        assert body["messages"][1]["role"] == "user"
        assert json.loads(body["messages"][1]["content"]) == context
        metadata = model.consume_call_metadata()
        assert metadata["usage"]["prompt_tokens"] == 100
        assert metadata["usage"]["completion_tokens"] == 20
        assert metadata["usage"]["total_tokens"] == 120
        assert metadata["response_model"] == "deepseek-flash"
        assert metadata["finish_reason"] == "stop"
        assert model.consume_call_metadata() is None


def test_deepseek_direct_prompt_uses_material_mode(monkeypatch):
    monkeypatch.setenv("DEEPSEEK_API_KEY", FAKE_KEY)
    with MockDeepSeekServer([_chat_response('{"action":"final","report":{}}')]) as server:
        model = DeepSeekChatModel(_deepseek_config(server.url))
        model.respond({"task": {"question": "q"}, "material": []})
        system_prompt = server.requests[0]["body"]["messages"][0]["content"]
        assert "直接材料" in system_prompt
        assert "不能调用工具" in system_prompt


def test_missing_api_key_has_clear_error_without_network(monkeypatch):
    monkeypatch.delenv("DEEPSEEK_API_KEY", raising=False)
    with pytest.raises(DeepSeekConfigError) as exc_info:
        DeepSeekChatModel(_deepseek_config("http://127.0.0.1:9"))
    assert "DEEPSEEK_API_KEY" in str(exc_info.value)


def test_http_retry_and_error_sanitization(monkeypatch):
    monkeypatch.setenv("DEEPSEEK_API_KEY", FAKE_KEY)
    responses = [
        (503, {"error": {"message": "service busy"}}),
        _chat_response('{"action":"final","report":{}}'),
    ]
    with MockDeepSeekServer(responses) as server:
        config = _deepseek_config(server.url, max_http_retries=1)
        model = DeepSeekChatModel(config)
        assert model.respond({"task": {}}).startswith("{")
        assert len(server.requests) == 2

    with MockDeepSeekServer(
        [(401, {"error": {"message": f"Incorrect API key {FAKE_KEY}"}})]
    ) as server:
        model = DeepSeekChatModel(
            _deepseek_config(server.url, max_http_retries=1)
        )
        with pytest.raises(DeepSeekAPIError) as exc_info:
            model.respond({"task": {}})
        message = str(exc_info.value)
        assert "HTTP 401" in message
        assert FAKE_KEY not in message
        assert "[REDACTED]" in message
        assert len(server.requests) == 1


def test_agent_loop_with_deepseek_records_tokens_and_replays_offline(
    pack_a, answer_a, monkeypatch, tmp_path
):
    monkeypatch.setenv("DEEPSEEK_API_KEY", FAKE_KEY)
    offline = run_agent(pack_a, RuleBasedMockModel(), clock=lambda: 0.0)
    responses = [
        _chat_response(
            content,
            usage={
                "prompt_tokens": 100,
                "completion_tokens": 20,
                "total_tokens": 120,
            },
        )
        for content in offline.model_responses
    ]
    with MockDeepSeekServer(responses) as server:
        model = DeepSeekChatModel(_deepseek_config(server.url))
        result = run_agent(pack_a, model, clock=lambda: 0.0)
        assert len(server.requests) == 6
        assert all(
            request["authorization"] == f"Bearer {FAKE_KEY}"
            for request in server.requests
        )
    assert result.stop_reason == "final_answer"
    assert result.report == offline.report
    assert result.report_valid is True
    assert result.model_name == "deepseek:deepseek-flash"
    assert len(result.model_events) == 6
    assert all("api_usage" in event for event in result.model_events)
    assert result.usage["api_calls"] == 6
    assert result.usage["api_prompt_tokens"] == 600
    assert result.usage["api_completion_tokens"] == 120
    assert result.usage["api_total_tokens"] == 720
    assert result.usage["token_source"] == "api"
    assert evaluate_run(result, answer_a)["root_cause_hit"] is True
    trace_text = json.dumps(result.to_dict(), ensure_ascii=False)
    assert FAKE_KEY not in trace_text
    trace_path = tmp_path / "deepseek_trace.json"
    trace_path.write_text(trace_text, encoding="utf-8")
    replay = replay_trace(trace_path)
    assert replay.ok is True
    assert replay.replayed["report"] == result.report


def test_direct_material_with_deepseek_records_tokens(monkeypatch):
    monkeypatch.setenv("DEEPSEEK_API_KEY", FAKE_KEY)
    pack = find_pack("A")
    offline = run_direct(pack, clock=lambda: 0.0)
    content = offline.model_responses[0]
    with MockDeepSeekServer(
        [
            _chat_response(
                content,
                usage={
                    "prompt_tokens": 700,
                    "completion_tokens": 150,
                    "total_tokens": 850,
                },
            )
        ]
    ) as server:
        model = DeepSeekChatModel(_deepseek_config(server.url))
        result = run_direct(pack, model=model, clock=lambda: 0.0)
        assert len(server.requests) == 1
        assert "直接材料" in server.requests[0]["body"]["messages"][0]["content"]
        assert "material" in json.loads(
            server.requests[0]["body"]["messages"][1]["content"]
        )
    assert result.stop_reason == "final_answer"
    assert result.report == offline.report
    assert result.usage["api_calls"] == 1
    assert result.usage["api_prompt_tokens"] == 700
    assert result.usage["api_total_tokens"] == 850
    assert result.usage["token_source"] == "api"


def test_cli_run_with_deepseek_provider_via_mock_server(
    pack_a, monkeypatch, capsys
):
    monkeypatch.setenv("DEEPSEEK_API_KEY", FAKE_KEY)
    offline = run_agent(pack_a, RuleBasedMockModel(), clock=lambda: 0.0)
    responses = [_chat_response(content) for content in offline.model_responses]
    with MockDeepSeekServer(responses) as server:
        code = cli.main(
            [
                "run",
                "--pack",
                "A",
                "--provider",
                "deepseek",
                "--base-url",
                server.url,
                "--no-save",
            ]
        )
        assert code == 0
        assert len(server.requests) == 6
    out = capsys.readouterr().out
    assert "结论：可以确认根因" in out
    assert "根因命中" in out
    assert "API 用量:" in out
    assert "total_tokens=720" in out
    assert FAKE_KEY not in out

    monkeypatch.delenv("DEEPSEEK_API_KEY", raising=False)
    assert (
        cli.main(["run", "--pack", "A", "--provider", "deepseek", "--no-save"])
        == 2
    )
    err = capsys.readouterr().err
    assert "DEEPSEEK_API_KEY" in err
    assert FAKE_KEY not in err


def test_cli_compare_with_deepseek_provider_via_mock_server(
    pack_a, monkeypatch, capsys
):
    monkeypatch.setenv("DEEPSEEK_API_KEY", FAKE_KEY)
    offline_agent = run_agent(pack_a, RuleBasedMockModel(), clock=lambda: 0.0)
    offline_direct = run_direct(pack_a, clock=lambda: 0.0)
    responses = [_chat_response(offline_direct.model_responses[0])] + [
        _chat_response(content) for content in offline_agent.model_responses
    ]
    with MockDeepSeekServer(responses) as server:
        code = cli.main(
            [
                "compare",
                "--pack",
                "A",
                "--provider",
                "deepseek",
                "--base-url",
                server.url,
                "--no-save",
            ]
        )
        assert code == 0
        assert len(server.requests) == 7
    out = capsys.readouterr().out
    assert "API tokens" in out
    assert "100+20=120" in out
    assert "固定流程" in out and "直接材料" in out and "自主工具" in out
    assert "根因命中" in out


def test_cli_eval_with_deepseek_provider_via_mock_server(
    pack_a, monkeypatch, capsys
):
    monkeypatch.setenv("DEEPSEEK_API_KEY", FAKE_KEY)
    offline_agent = run_agent(pack_a, RuleBasedMockModel(), clock=lambda: 0.0)
    offline_direct = run_direct(pack_a, clock=lambda: 0.0)
    responses = [_chat_response(offline_direct.model_responses[0])] + [
        _chat_response(content) for content in offline_agent.model_responses
    ]
    with MockDeepSeekServer(responses) as server:
        code = cli.main(
            [
                "eval",
                "--packs",
                "A",
                "--methods",
                "direct,agent",
                "--provider",
                "deepseek",
                "--base-url",
                server.url,
                "--no-save",
            ]
        )
        assert code == 0
        assert len(server.requests) == 7
    out = capsys.readouterr().out
    assert "评测集: 1 个场景（A）" in out
    assert "API tokens" in out
    assert "720" in out
    assert FAKE_KEY not in out
