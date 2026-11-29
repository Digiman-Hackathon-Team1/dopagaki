"""`POST /api/agent/chat/stream` SSE 응답. 가짜 LLM을 쓰므로 API 키가 필요 없다."""

import json
import threading
from collections.abc import Iterator
from typing import get_args
from uuid import uuid4

import pytest
from agent_fakes import (
    FailingChatModel,
    FakeChatModel,
    fake_model,
    reply_message,
    tool_call,
)
from fastapi.testclient import TestClient
from langchain_core.messages import AIMessage, AIMessageChunk
from langgraph.checkpoint.memory import InMemorySaver
from pydantic import ConfigDict

from api.agent import service as agent_service
from api.agent.config import AgentSettings, get_settings
from api.agent.graph import build_graph
from api.agent.schemas import ProgressStage
from api.agent.service import (
    FALLBACK_ANSWER,
    TOOL_STAGES,
    DailyUsage,
    _ProgressStream,
    get_agent,
)
from api.agent.tools import TOOLS
from api.main import app

USER_ID = str(uuid4())


@pytest.fixture
def client(monkeypatch: pytest.MonkeyPatch) -> Iterator[TestClient]:
    monkeypatch.setattr(agent_service, "daily_usage", DailyUsage())
    yield TestClient(app)
    app.dependency_overrides.clear()


def use_graph(graph) -> None:
    app.dependency_overrides[get_agent] = lambda: graph


def stream(client: TestClient, message: str = "안녕", **body) -> list[dict]:
    """SSE 이벤트의 data를 순서대로 돌려준다."""
    with client.stream(
        "POST",
        "/api/agent/chat/stream",
        json={"userId": USER_ID, "message": message, "lang": "ko", **body},
    ) as response:
        assert response.status_code == 200
        assert response.headers["content-type"].startswith("text/event-stream")
        lines = [line for line in response.iter_lines() if line.startswith("data:")]
    return [json.loads(line.removeprefix("data:")) for line in lines]


def deltas(events: list[dict]) -> str:
    return "".join(e["text"] for e in events if e["type"] == "delta")


def test_stream_sends_start_deltas_then_done(client: TestClient) -> None:
    answer = "안녕하세요. 어떤 시술이 궁금하세요?\n편하게 물어보세요"
    use_graph(
        build_graph(fake_model(reply_message(answer)), checkpointer=InMemorySaver())
    )

    events = stream(client)

    assert events[0]["type"] == "start"
    assert events[-1]["type"] == "done"
    assert [e["type"] for e in events[1:-1]] == ["delta"] * (len(events) - 2)
    done = events[-1]["response"]
    assert done["threadId"] == events[0]["threadId"]
    assert done["answer"] == answer
    assert done["fallback"] is None
    # 문장·줄 단위로 나눠 보내고, 다음 칸이 시작되면 남은 글을 보낸다.
    sent = [e["text"] for e in events if e["type"] == "delta"]
    assert sent[0] == "안녕하세요."
    assert deltas(events) == answer


def test_stream_done_matches_chat_response(client: TestClient) -> None:
    use_graph(
        build_graph(
            fake_model(reply_message("A."), reply_message("A.")),
            checkpointer=InMemorySaver(),
        )
    )
    thread_id = str(uuid4())

    streamed = stream(client, threadId=thread_id)[-1]["response"]
    chat = client.post(
        "/api/agent/chat",
        json={
            "userId": str(uuid4()),
            "message": "안녕",
            "lang": "ko",
            "threadId": thread_id,
        },
    ).json()

    assert set(streamed) == set(chat)
    assert streamed["answer"] == chat["answer"]


def test_stream_skips_tool_call_steps(client: TestClient) -> None:
    model = fake_model(
        tool_call("resolve_location", {"query": "강남역"}),
        reply_message("강남역 근처로 찾았어요. 원하는 시술을 알려 주세요."),
    )
    use_graph(build_graph(model, tools=TOOLS, checkpointer=InMemorySaver()))

    events = stream(client, "강남역 근처")

    assert deltas(events) == "강남역 근처로 찾았어요. 원하는 시술을 알려 주세요."
    assert events[-1]["response"]["answer"] == deltas(events)


def progress(events: list[dict]) -> list[str]:
    return [e["stage"] for e in events if e["type"] == "progress"]


def test_stream_sends_tool_progress_before_answer(client: TestClient) -> None:
    """도구를 부르기 시작하면 그 단계를 답변 글보다 먼저 알린다(#107)."""
    model = fake_model(
        tool_call("resolve_location", {"query": "강남역"}),
        reply_message("강남역 근처로 찾았어요. 원하는 시술을 알려 주세요."),
    )
    use_graph(build_graph(model, tools=TOOLS, checkpointer=InMemorySaver()))

    events = stream(client, "강남역 근처")

    types = [e["type"] for e in events]
    assert types[0] == "start"
    assert types[1] == "progress"
    assert "delta" in types and types.index("progress") < types.index("delta")
    assert types[-1] == "done"
    assert progress(events) == ["location"]


def test_stream_sends_each_stage_once_in_order(client: TestClient) -> None:
    """같은 도구를 한 번에 여러 번 불러도 한 번만, 단계가 바뀌면 바뀐 순서대로 알린다."""
    twice = AIMessage(
        content="",
        tool_calls=[
            {"name": "resolve_location", "args": {"query": "홍대"}, "id": "c1"},
            {"name": "resolve_location", "args": {"query": "강남역"}, "id": "c2"},
        ],
    )
    model = fake_model(
        twice,
        tool_call("match_jp_treatment", {"query": "ハイフ"}, "c3"),
        reply_message("찾았어요."),
    )
    use_graph(build_graph(model, tools=TOOLS, checkpointer=InMemorySaver()))

    events = stream(client, "홍대랑 강남역 근처 하이후")

    assert progress(events) == ["location", "jp_match"]


def test_stream_sends_progress_once_across_steps_and_before_fallback(
    client: TestClient,
) -> None:
    """같은 도구를 다음 단계에서 다시 불러도 한 번만 오고, 그 뒤 LLM이 실패해도 마지막은 시세표 안내 done이다."""
    model = fake_model(
        tool_call("resolve_location", {"query": "홍대"}, "c1"),
        tool_call("resolve_location", {"query": "강남역"}, "c2"),
    )
    use_graph(build_graph(model, tools=TOOLS, checkpointer=InMemorySaver()))

    events = stream(client, "홍대랑 강남역")

    # 세 번째 호출은 응답이 남아 있지 않아 실패한다.
    assert progress(events) == ["location"]
    assert events[-1]["type"] == "done"
    assert events[-1]["response"]["fallback"] is not None


def test_progress_reads_tool_name_from_first_chunk_only() -> None:
    """실제 Claude 스트림은 도구 이름을 첫 조각에만 싣고, 입력은 이름 없는 조각으로 이어 보낸다.
    한 메시지에서 서로 다른 도구를 같이 부르면 부른 순서대로 단계를 알린다."""
    chunks = [
        AIMessageChunk(
            content="",
            tool_call_chunks=[
                {"name": "resolve_location", "args": "", "id": "c1", "index": 0}
            ],
        ),
        AIMessageChunk(
            content="",
            tool_call_chunks=[
                {"name": None, "args": '{"query": "홍대"}', "id": None, "index": 0}
            ],
        ),
        AIMessageChunk(
            content="",
            tool_call_chunks=[
                {"name": "search_clinics", "args": "", "id": "c2", "index": 1}
            ],
        ),
        AIMessageChunk(
            content="",
            tool_call_chunks=[
                {"name": None, "args": '{"menu_id": "x"}', "id": None, "index": 1}
            ],
        ),
    ]
    tracker = _ProgressStream()

    assert [stage for c in chunks for stage in tracker.feed(c)] == [
        "location",
        "clinics",
    ]


def test_stream_without_tools_sends_no_progress(client: TestClient) -> None:
    """도구를 부르지 않는 턴(인사, 안전 정지)에는 진행 단계를 보내지 않는다."""
    use_graph(
        build_graph(
            fake_model(
                reply_message("안녕하세요."),
                reply_message("지금은 권하지 않아요.", safety_stop=True),
            ),
            tools=TOOLS,
            checkpointer=InMemorySaver(),
        )
    )

    assert progress(stream(client)) == []
    assert progress(stream(client, "임신 중인데 리쥬란 싼 곳")) == []


def test_every_tool_has_a_progress_stage() -> None:
    """도구를 더하고 단계를 빠뜨리면 화면에 진행 문구가 안 바뀐다. 단계 값은 모두 쓰인다."""
    assert set(TOOL_STAGES) == {tool.name for tool in TOOLS}
    assert set(TOOL_STAGES.values()) == set(get_args(ProgressStage))


def test_stream_holds_back_sentences_with_unknown_amounts(client: TestClient) -> None:
    # 도구 결과에 없는 금액이 든 문장은 스트림에도 나오지 않는다(finalize와 같은 규칙).
    answer = "슈링크는 리프팅 시술이에요. 보통 99,000원 정도예요. 병원을 찾아볼까요?"
    use_graph(
        build_graph(fake_model(reply_message(answer)), checkpointer=InMemorySaver())
    )

    events = stream(client)

    assert "99,000" not in deltas(events)
    assert "99,000" not in events[-1]["response"]["answer"]
    assert events[-1]["response"]["answer"].startswith(deltas(events))


def test_stream_without_api_key_sends_fallback(client: TestClient) -> None:
    app.dependency_overrides[get_settings] = lambda: AgentSettings(_env_file=None)

    events = stream(client)

    assert [e["type"] for e in events] == ["start", "done"]
    assert events[-1]["response"]["fallback"] == "error"
    assert events[-1]["response"]["answer"] == FALLBACK_ANSWER["error"]["ko"]


def test_stream_llm_error_sends_fallback(client: TestClient) -> None:
    model = FailingChatModel(messages=iter([reply_message("안녕")]), failures=5)
    use_graph(build_graph(model, checkpointer=InMemorySaver()))

    events = stream(client)

    assert events[-1]["type"] == "done"
    assert events[-1]["response"]["fallback"] == "error"


def test_stream_daily_limit_sends_fallback(client: TestClient) -> None:
    use_graph(
        build_graph(fake_model(reply_message("A.")), checkpointer=InMemorySaver())
    )
    app.dependency_overrides[get_settings] = lambda: AgentSettings(
        _env_file=None, anthropic_api_key="test-key", agent_user_daily_limit=0
    )

    events = stream(client)

    assert [e["type"] for e in events] == ["start", "done"]
    assert events[-1]["response"]["fallback"] == "daily_limit"


def test_stream_rejects_invalid_request(client: TestClient) -> None:
    response = client.post(
        "/api/agent/chat/stream", json={"userId": "x", "message": "", "lang": "en"}
    )

    assert response.status_code == 422


def test_stream_is_documented_as_event_stream() -> None:
    operation = app.openapi()["paths"]["/api/agent/chat/stream"]["post"]

    assert operation["operationId"] == "streamAgentChat"
    assert "text/event-stream" in operation["responses"]["200"]["content"]


def test_stream_sends_delta_while_llm_is_still_writing(client: TestClient) -> None:
    """앞 문장 delta는 LLM이 뒷부분을 쓰는 동안 나간다(그래프를 비동기로 돌려도 조각을 모아 두지 않는다)."""
    sent_first = threading.Event()

    class PausingModel(FakeChatModel):
        model_config = ConfigDict(arbitrary_types_allowed=True)
        gate: threading.Event

        def _stream(self, messages, stop=None, run_manager=None, **kwargs):
            for i, chunk in enumerate(
                super()._stream(messages, stop=stop, run_manager=run_manager, **kwargs)
            ):
                if i and "끝" in chunk.text:
                    # 첫 문장을 받은 화면이 gate를 열 때까지 뒷부분을 쓰지 않는다.
                    assert self.gate.wait(5), (
                        "첫 delta가 LLM이 끝나기 전에 나가지 않았다"
                    )
                yield chunk

    model = PausingModel(
        messages=iter([reply_message("첫 문장이에요. 끝")]), gate=sent_first
    )
    use_graph(build_graph(model, checkpointer=InMemorySaver()))

    events = []
    with client.stream(
        "POST",
        "/api/agent/chat/stream",
        json={"userId": USER_ID, "message": "안녕", "lang": "ko"},
    ) as response:
        for line in response.iter_lines():
            if not line.startswith("data:"):
                continue
            events.append(json.loads(line.removeprefix("data:")))
            if events[-1]["type"] == "delta":
                sent_first.set()

    assert next(e["text"] for e in events if e["type"] == "delta") == "첫 문장이에요."
    assert events[-1]["response"]["answer"] == "첫 문장이에요. 끝"
