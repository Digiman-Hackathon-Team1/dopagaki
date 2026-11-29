"""서버 시작 준비(`warm_up`). 가짜 환율·키로 돌리므로 네트워크와 API 키가 필요 없다."""

import logging

import pytest
from fastapi.testclient import TestClient

import api.main as main_module
from api.agent import service as agent_service
from api.agent.config import AgentSettings
from api.domain.catalog import get_catalog
from api.domain.fx import FxProvider


def settings(**values) -> AgentSettings:
    return AgentSettings(_env_file=None, **values)


def test_warm_up_builds_agent_and_reads_fx(monkeypatch: pytest.MonkeyPatch) -> None:
    refreshed: list[bool] = []

    class Provider(FxProvider):
        def refresh(self):
            refreshed.append(True)
            return super().refresh()

    provider = Provider(None, get_catalog().fx)
    monkeypatch.setattr(agent_service, "get_fx_provider", lambda: provider)
    agent_service._graph_for.cache_clear()

    agent_service.warm_up(settings(anthropic_api_key="test-key"))

    assert refreshed == [True]
    # 그래프와 LLM 클라이언트가 만들어져, 첫 요청은 캐시된 것을 쓴다.
    assert agent_service._graph_for.cache_info().currsize == 1


def test_warm_up_failure_does_not_stop_server(
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    def broken():
        raise RuntimeError("web down")

    monkeypatch.setattr(agent_service, "get_fx_provider", broken)
    calls: list[str] = []
    monkeypatch.setattr(agent_service, "get_locations", lambda: calls.append("loc"))

    with caplog.at_level(logging.ERROR):
        agent_service.warm_up(settings())

    # 실패한 준비는 로그만 남기고 나머지 준비는 계속한다. 키가 없으면 그래프는 만들지 않는다.
    assert calls == ["loc"]
    assert "fx" in caplog.text


def test_server_start_runs_warm_up(monkeypatch: pytest.MonkeyPatch) -> None:
    calls: list[bool] = []
    monkeypatch.setattr(main_module, "warm_up", lambda: calls.append(True))

    with TestClient(main_module.app) as client:
        assert calls == [True]
        assert client.get("/api/health").json() == {"status": "ok"}


def test_server_start_widens_graph_thread_pool(monkeypatch: pytest.MonkeyPatch) -> None:
    import asyncio

    monkeypatch.setattr(main_module, "warm_up", lambda: None)
    seen: list[int] = []

    @main_module.app.get("/_test/executor")
    async def executor_size() -> None:
        loop = asyncio.get_running_loop()
        seen.append(loop._default_executor._max_workers)

    try:
        with TestClient(main_module.app) as client:
            client.get("/_test/executor")
    finally:
        main_module.app.router.routes.pop()

    assert seen == [main_module.GRAPH_THREADS]
