"""한 턴에 대화 기억(체크포인트)을 읽는 횟수. 대화가 길수록 읽을 때마다 기록 전체를 되살리므로 적게 읽는다.

가짜 LLM을 쓰므로 API 키가 필요 없다.
"""

import json
from collections.abc import Iterator
from uuid import uuid4

import pytest
from agent_fakes import fake_model, reply_message, tool_call
from fastapi.testclient import TestClient
from langgraph.checkpoint.memory import InMemorySaver

from api.agent import service as agent_service
from api.agent.config import AgentSettings, get_settings
from api.agent.graph import build_graph
from api.agent.service import Conversations, DailyUsage, get_agent
from api.agent.tools import TOOLS
from api.main import app


class CountingSaver(InMemorySaver):
    """get_tuple(대화 기억 읽기) 횟수를 센다. get_state도 이것으로 읽는다."""

    reads = 0

    def get_tuple(self, config):
        self.reads += 1
        return super().get_tuple(config)


@pytest.fixture
def client(monkeypatch: pytest.MonkeyPatch) -> Iterator[TestClient]:
    monkeypatch.setattr(agent_service, "daily_usage", DailyUsage())
    monkeypatch.setattr(agent_service, "conversations", Conversations())
    app.dependency_overrides[get_settings] = lambda: AgentSettings(
        _env_file=None, anthropic_api_key="test-key"
    )
    yield TestClient(app)
    app.dependency_overrides.clear()


def send(client: TestClient, path: str, body: dict) -> dict:
    if path == "chat":
        return client.post("/api/agent/chat", json=body).json()
    with client.stream("POST", "/api/agent/chat/stream", json=body) as response:
        lines = [line for line in response.iter_lines() if line.startswith("data:")]
    return json.loads(lines[-1].removeprefix("data:"))["response"]


@pytest.mark.parametrize("path", ["chat", "stream"])
def test_turn_reads_conversation_memory_twice(client: TestClient, path: str) -> None:
    saver = CountingSaver()
    model = fake_model(
        tool_call("search_clinics", {"menu_id": "rejuran-2cc"}),
        reply_message("리쥬란 답이에요."),
        reply_message("둘째 답이에요."),
    )
    app.dependency_overrides[get_agent] = lambda: build_graph(
        model, tools=TOOLS, checkpointer=saver
    )
    body = {"userId": str(uuid4()), "threadId": str(uuid4()), "lang": "ko"}

    for message, answer in [("리쥬란", "리쥬란 답이에요."), ("또", "둘째 답이에요.")]:
        saver.reads = 0
        response = send(client, path, {**body, "message": message})
        assert response["answer"] == answer
        # 턴 시작 때 한 번(언어·턴 상한·데모 판별), 그래프가 이어 갈 때 한 번.
        assert saver.reads == 2


def test_early_reply_does_not_read_again(client: TestClient) -> None:
    saver = CountingSaver()
    app.dependency_overrides[get_settings] = lambda: AgentSettings(
        _env_file=None, anthropic_api_key="test-key", agent_user_daily_limit=1
    )
    app.dependency_overrides[get_agent] = lambda: build_graph(
        fake_model(reply_message("첫 답이에요.")), checkpointer=saver
    )
    body = {"userId": str(uuid4()), "threadId": str(uuid4()), "lang": "ko"}
    send(client, "chat", {**body, "message": "첫 질문"})

    saver.reads = 0
    over = send(client, "chat", {**body, "message": "둘째 질문"})

    assert over["fallback"] == "daily_limit"
    assert saver.reads == 1
