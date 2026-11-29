"""턴 시간 구조화 로그(설계 문서 6장 관측, 이슈 #116). 가짜 LLM을 쓰므로 API 키가 필요 없다."""

import json
import logging
from collections.abc import Iterator
from uuid import uuid4

import pytest
from agent_fakes import fake_model, reply_message, tool_call
from fastapi.testclient import TestClient
from langchain_core.messages import AIMessage, AIMessageChunk
from langchain_core.outputs import ChatGeneration, ChatGenerationChunk, LLMResult
from langgraph.checkpoint.memory import InMemorySaver

from api.agent import service as agent_service
from api.agent import timing as timing_module
from api.agent.graph import build_graph
from api.agent.service import DailyUsage, get_agent
from api.agent.timing import TIMING_LOG, TurnTimer
from api.agent.tools import TOOLS
from api.main import app

# 건강 정보가 들어 있을 수 있는 메시지. 로그에 남으면 안 된다.
MESSAGE = "임신 중인데 리쥬란 싼 곳"


@pytest.fixture
def client(monkeypatch: pytest.MonkeyPatch) -> Iterator[TestClient]:
    monkeypatch.setattr(agent_service, "daily_usage", DailyUsage())
    yield TestClient(app)
    app.dependency_overrides.clear()


def _graph():
    return build_graph(
        fake_model(
            tool_call("search_clinics", {"menu_id": "rejuran-2cc"}),
            reply_message("리쥬란은 이곳이 싸요. 확인해 보세요."),
        ),
        tools=TOOLS,
        checkpointer=InMemorySaver(),
    )


def _timing_records(caplog: pytest.LogCaptureFixture) -> list[logging.LogRecord]:
    return [r for r in caplog.records if r.getMessage().startswith(TIMING_LOG)]


def _post(client: TestClient, path: str) -> None:
    body = {"userId": str(uuid4()), "message": MESSAGE, "lang": "ko"}
    if path.endswith("stream"):
        with client.stream("POST", path, json=body) as response:
            assert response.status_code == 200
            list(response.iter_lines())
    else:
        assert client.post(path, json=body).status_code == 200


def test_stream_turn_logs_call_phases_in_order(
    client: TestClient, caplog: pytest.LogCaptureFixture
) -> None:
    app.dependency_overrides[get_agent] = _graph
    caplog.set_level(logging.INFO, logger="api.agent.service")

    _post(client, "/api/agent/chat/stream")

    [record] = _timing_records(caplog)
    timing = record.turn_timing
    # 문장과 레코드 값이 같고, 메시지 본문·도구 입력은 남기지 않는다.
    assert json.loads(record.getMessage().removeprefix(TIMING_LOG + " ")) == timing
    assert "임신" not in record.getMessage()
    assert "rejuran" not in record.getMessage()

    assert timing["mode"] == "stream"
    assert timing["fallback"] is None
    middle, last = timing["llm"]
    assert middle["tools"] == ["search_clinics"]
    # 도구만 부르는 호출에는 응답 칸 글이 없다.
    assert middle["text"] is None and middle["answer"] is None
    assert last["tools"] == []
    assert (
        last["start"] <= last["first"] <= last["text"] <= last["answer"] <= last["end"]
    )
    [tool] = timing["tools"]
    assert tool["name"] == "search_clinics"
    assert middle["end"] <= tool["start"] <= tool["end"] <= last["start"]
    # 화면 첫 글자는 answer가 시작된 뒤, 턴이 끝나기 전이다.
    assert last["answer"] <= timing["first_delta_s"] <= timing["total_s"]


def test_chat_turn_logs_calls_without_stream_phases(
    client: TestClient, caplog: pytest.LogCaptureFixture
) -> None:
    app.dependency_overrides[get_agent] = _graph
    caplog.set_level(logging.INFO, logger="api.agent.service")

    _post(client, "/api/agent/chat")

    [record] = _timing_records(caplog)
    timing = record.turn_timing
    assert timing["mode"] == "chat"
    assert timing["first_delta_s"] is None
    assert [c["tools"] for c in timing["llm"]] == [["search_clinics"], []]
    # 스트리밍이 아니면 조각을 받지 않는다.
    assert all(c["first"] is None for c in timing["llm"])
    assert [t["name"] for t in timing["tools"]] == ["search_clinics"]


def test_turn_without_graph_logs_fallback(
    client: TestClient, caplog: pytest.LogCaptureFixture
) -> None:
    # API 키가 없으면 그래프를 돌리지 않고 시세표 안내로 답한다.
    app.dependency_overrides[get_agent] = lambda: None
    caplog.set_level(logging.INFO, logger="api.agent.service")

    _post(client, "/api/agent/chat/stream")

    [record] = _timing_records(caplog)
    assert record.turn_timing["fallback"] == "error"
    assert record.turn_timing["llm"] == []
    assert record.turn_timing["tools"] == []


def _token(timer: TurnTimer, run_id, content, **chunk_kwargs) -> None:
    chunk = AIMessageChunk(content=content, **chunk_kwargs)
    timer.on_llm_new_token(
        chunk.text, run_id=run_id, chunk=ChatGenerationChunk(message=chunk)
    )


def test_thinking_chunks_are_not_counted_as_text(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # 부를 때마다 1초씩 가는 시계. 조각마다 시각이 달라 순서를 엄격하게 본다.
    ticks = iter(range(100))
    monkeypatch.setattr(timing_module.time, "perf_counter", lambda: next(ticks))
    timer = TurnTimer()
    run_id = uuid4()
    timer.on_chat_model_start({}, [[]], run_id=run_id)
    _token(timer, run_id, [{"type": "thinking", "thinking": "음", "index": 0}])
    _token(
        timer, run_id, [{"type": "text", "text": '{"condition_summary": "', "index": 1}]
    )
    _token(timer, run_id, [{"type": "text", "text": '", "answer": "', "index": 1}])
    _token(timer, run_id, [{"type": "text", "text": "리쥬란", "index": 1}])
    message = AIMessage(
        content="",
        usage_metadata={
            "input_tokens": 10,
            "output_tokens": 300,
            "total_tokens": 310,
            "output_token_details": {"reasoning": 120},
        },
    )
    timer.on_llm_end(
        LLMResult(generations=[[ChatGeneration(message=message)]]), run_id=run_id
    )

    [call] = timer.record(mode="stream", fallback=None)["llm"]
    # thinking 조각이 첫 조각이고, 글 조각은 그 뒤, answer 시작은 answer 글이 처음 온 때다.
    assert call["first"] < call["text"] < call["answer"] <= call["end"]
    assert call["output"] == 300
    assert call["reasoning"] == 120


def test_tool_call_chunks_are_not_text() -> None:
    timer = TurnTimer()
    run_id = uuid4()
    timer.on_chat_model_start({}, [[]], run_id=run_id)
    _token(
        timer,
        run_id,
        "",
        tool_call_chunks=[{"name": "plan_trip", "args": "{}", "id": "c1", "index": 0}],
    )
    timer.on_llm_end(
        LLMResult(generations=[[ChatGeneration(message=AIMessage(content=""))]]),
        run_id=run_id,
    )

    [call] = timer.record(mode="stream", fallback=None)["llm"]
    assert call["first"] is not None
    assert call["text"] is None and call["answer"] is None


def test_failed_llm_and_tool_are_recorded_with_error() -> None:
    timer = TurnTimer()
    llm_id, tool_id = uuid4(), uuid4()
    timer.on_chat_model_start({}, [[]], run_id=llm_id)
    timer.on_llm_error(TimeoutError(), run_id=llm_id)
    timer.on_tool_start({"name": "search_clinics"}, "{}", run_id=tool_id)
    timer.on_tool_error(ValueError(), run_id=tool_id)

    record = timer.record(mode="chat", fallback="error")
    assert record["llm"][0]["error"] == "TimeoutError"
    assert record["tools"][0] == {
        "name": "search_clinics",
        "start": record["tools"][0]["start"],
        "end": record["tools"][0]["end"],
        "error": "ValueError",
    }
