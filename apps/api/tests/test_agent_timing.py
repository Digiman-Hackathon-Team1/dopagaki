"""턴 시간 구조화 로그(설계 문서 6장 관측, 이슈 #116). 가짜 LLM을 쓰므로 API 키가 필요 없다."""

import json
import logging
from collections.abc import Iterator
from uuid import uuid4

import pytest
from agent_fakes import FailingChatModel, fake_model, reply_message, tool_call
from fastapi.testclient import TestClient
from langchain_core.messages import AIMessage, AIMessageChunk
from langchain_core.outputs import ChatGeneration, ChatGenerationChunk, LLMResult
from langgraph.checkpoint.memory import InMemorySaver

from api.agent import service as agent_service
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


def test_thinking_chunks_are_not_counted_as_text() -> None:
    # 부를 때마다 1초씩 가는 시계. 조각마다 시각이 달라 순서를 엄격하게 본다.
    ticks = iter(range(100))
    timer = TurnTimer(clock=lambda: next(ticks))
    run_id = uuid4()
    timer.on_chat_model_start({}, [[]], run_id=run_id)
    # Anthropic은 내용 없이 사용량만 담은 시작 조각(message_start)을 먼저 보낸다. 첫 조각으로 세지 않는다.
    _token(timer, run_id, "")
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
    # 시계: 0 타이머 생성, 1 호출 시작, 2 빈 조각, 3 thinking, 4·5 answer 앞 글, 6 answer 글, 7 끝.
    assert (call["start"], call["first"], call["text"], call["answer"]) == (1, 3, 4, 6)
    assert call["end"] == 7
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


def test_answer_after_other_fields_stops_reading() -> None:
    # 질문 묶음만 보내는 턴처럼 answer가 비면, answer 뒤 칸이 보일 때 읽기를 멈춘다.
    timer = TurnTimer()
    run_id = uuid4()
    timer.on_chat_model_start({}, [[]], run_id=run_id)
    _token(timer, run_id, '{"condition_summary": "", "answer": "", "card_reasons": [')
    assert timer._raw[run_id] is None
    _token(timer, run_id, "]}")
    timer.on_llm_end(
        LLMResult(generations=[[ChatGeneration(message=AIMessage(content=""))]]),
        run_id=run_id,
    )

    [call] = timer.record(mode="stream", fallback=None)["llm"]
    assert call["text"] is not None and call["answer"] is None


def _stream_timing(client: TestClient, caplog: pytest.LogCaptureFixture, graph) -> dict:
    app.dependency_overrides[get_agent] = lambda: graph
    caplog.set_level(logging.INFO, logger="api.agent.service")
    _post(client, "/api/agent/chat/stream")
    [record] = _timing_records(caplog)
    return record.turn_timing


def test_parallel_tools_are_each_recorded(
    client: TestClient, caplog: pytest.LogCaptureFixture
) -> None:
    both = AIMessage(
        content="",
        tool_calls=[
            {"name": "search_clinics", "args": {"menu_id": "rejuran-2cc"}, "id": "a"},
            {"name": "search_clinics", "args": {"menu_id": "juvelook-2cc"}, "id": "b"},
        ],
    )
    graph = build_graph(
        fake_model(both, reply_message("두 시술을 비교했어요.")),
        tools=TOOLS,
        checkpointer=InMemorySaver(),
    )

    timing = _stream_timing(client, caplog, graph)

    assert timing["llm"][0]["tools"] == ["search_clinics", "search_clinics"]
    assert [t["name"] for t in timing["tools"]] == ["search_clinics"] * 2
    assert all("error" not in t for t in timing["tools"])
    assert timing["done_s"] <= timing["total_s"]


def test_empty_reply_retry_and_llm_failure_are_recorded(
    client: TestClient, caplog: pytest.LogCaptureFixture
) -> None:
    # 빈 응답이면 그래프가 한 번 다시 요청한다. 두 호출 모두 남는다.
    graph = build_graph(
        fake_model(AIMessage(content=""), reply_message("다시 답했어요.")),
        tools=TOOLS,
        checkpointer=InMemorySaver(),
    )
    timing = _stream_timing(client, caplog, graph)
    assert len(timing["llm"]) == 2
    assert timing["llm"][0]["tools"] == []
    assert timing["fallback"] is None

    caplog.clear()
    failing = FailingChatModel(messages=iter([reply_message("안 나감")]), failures=5)
    graph = build_graph(failing, tools=TOOLS, checkpointer=InMemorySaver())
    timing = _stream_timing(client, caplog, graph)
    assert timing["fallback"] == "error"
    assert timing["llm"] and all(c["error"] == "RuntimeError" for c in timing["llm"])
