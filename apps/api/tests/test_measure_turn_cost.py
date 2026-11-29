"""`scripts/measure_turn_cost.py`의 토큰 분해·비용·요약 계산과 가짜 LLM 한 바퀴(이슈 #59, #116)."""

import argparse
import logging
import sys
from pathlib import Path

import pytest
from agent_fakes import fake_model, reply_message, tool_call
from fastapi.testclient import TestClient
from langgraph.checkpoint.memory import InMemorySaver

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))

from eval_scenarios import Scenario, Turn
from measure_turn_cost import (
    PRICES,
    Variant,
    _GraphLogCounter,
    _run_scenario,
    _TimingCapture,
    attach_timing,
    input_cost,
    interleaved,
    output_cost,
    p90,
    parse_variant,
    split_usage,
    summarize_phases,
    summarize_roundtrips,
    summarize_rows,
    turn_phases,
)

from api.agent import service as agent_service
from api.agent.graph import build_graph
from api.agent.service import DailyUsage, get_agent
from api.agent.tools import TOOLS
from api.main import app


def test_split_usage_uses_ttl_breakdown_when_present() -> None:
    # langchain-anthropic의 input_tokens는 캐시 읽기·쓰기를 더한 전체 입력이다.
    usage = {
        "input_tokens": 12_000,
        "output_tokens": 300,
        "input_token_details": {
            "cache_read": 9_000,
            "cache_creation": 0,
            "ephemeral_5m_input_tokens": 2_500,
            "ephemeral_1h_input_tokens": 0,
        },
    }

    assert split_usage(usage) == {
        "input_total": 12_000,
        "uncached": 500,
        "cache_write_5m": 2_500,
        "cache_write_1h": 0,
        "cache_read": 9_000,
        "output": 300,
    }


def test_split_usage_falls_back_to_generic_cache_creation() -> None:
    usage = {
        "input_tokens": 1_000,
        "output_tokens": 10,
        "input_token_details": {"cache_read": 0, "cache_creation": 600},
    }

    split = split_usage(usage)

    assert split["cache_write_5m"] == 600
    assert split["uncached"] == 400


def test_split_usage_without_cache_details() -> None:
    split = split_usage({"input_tokens": 5_000, "output_tokens": 100})

    assert split["uncached"] == 5_000
    assert split["cache_read"] == split["cache_write_5m"] == 0


def test_input_cost_weights_cache_write_and_read() -> None:
    call = {
        "uncached": 1_000_000,
        "cache_write_5m": 1_000_000,
        "cache_write_1h": 1_000_000,
        "cache_read": 1_000_000,
    }

    # $0.10 × (1 + 1.25 + 2 + 0.1)
    assert input_cost(call) == pytest.approx(0.435)


def test_cost_uses_the_model_of_the_call() -> None:
    call = {
        "model": "claude-sonnet-5-5",
        "uncached": 1_000_000,
        "cache_write_5m": 1_000_000,
        "cache_write_1h": 0,
        "cache_read": 1_000_000,
        "output": 1_000_000,
    }

    # Sonnet 5.5: 입력 $2 × (1 + 1.25) + 캐시 읽기 $0.10, 출력 $10
    assert input_cost(call) == pytest.approx(4.6)
    assert output_cost(call) == pytest.approx(10.0)
    # model이 없는 앞 버전 기록은 Haiku 단가다.
    assert output_cost({**call, "model": None}) == pytest.approx(0.5)
    assert set(PRICES) >= {"claude-haiku-5-5", "claude-sonnet-5-5"}


def test_parse_variant_reads_label_model_and_effort() -> None:
    assert parse_variant("sonnet-low=claude-sonnet-5-5:low") == Variant(
        "sonnet-low", "claude-sonnet-5-5", "low"
    )
    for bad in (
        "claude-haiku-5-5:low",
        "a=claude-haiku-5-5",
        "a=claude-haiku-5-5:fast",
    ):
        with pytest.raises(argparse.ArgumentTypeError):
            parse_variant(bad)


def test_interleaved_alternates_variant_order_per_scenario() -> None:
    a, b = Variant("a", "m", "low"), Variant("b", "m", "medium")
    s1 = Scenario("x1", "k", "ko", "g", (Turn("1"),))
    s2 = Scenario("x2", "k", "ko", "g", (Turn("2"),))

    order = [(rep, s.id, v.label) for rep, s, v in interleaved(2, [s1, s2], [a, b])]

    assert order == [
        (1, "x1", "a"),
        (1, "x1", "b"),
        (1, "x2", "b"),
        (1, "x2", "a"),
        (2, "x1", "a"),
        (2, "x1", "b"),
        (2, "x2", "b"),
        (2, "x2", "a"),
    ]


def test_p90_is_nearest_rank() -> None:
    assert p90([float(v) for v in range(1, 11)]) == 9.0
    assert p90([3.0]) == 3.0


def _call(turn: int, call_idx: int, read: int, total: int = 1_000) -> dict:
    return {
        "kind": "call",
        "turn": turn,
        "call_idx": call_idx,
        "input_total": total,
        "uncached": total - read,
        "cache_write_5m": 0,
        "cache_write_1h": 0,
        "cache_read": read,
        "output": 0,
    }


def _turn(ttft: float, total: float) -> dict:
    return {
        "kind": "turn",
        "ttft_s": ttft,
        "total_s": total,
        "has_delta": True,
        "passed": True,
        "fallback": None,
        "unrecorded_retries": 0,
        "unrecorded_failures": 0,
    }


def test_summary_counts_cache_reads_for_completion_criteria() -> None:
    rows = [
        _call(1, 0, read=0),
        _call(1, 1, read=800),
        _turn(2.0, 4.0),
        _call(2, 0, read=900),
        _call(2, 1, read=0),
        _turn(1.0, 3.0),
    ]

    s = summarize_rows(rows)

    assert s["turns"] == 2
    assert s["calls_per_turn"] == 2
    assert s["cache_hit_rate"] == pytest.approx(1_700 / 4_000)
    # 2턴째 첫 호출은 읽었고, 한 턴 안 두 번째 호출은 두 번 중 한 번만 읽었다.
    assert s["next_turn_first_call_read"] == 1.0
    assert s["in_turn_later_call_read"] == 0.5
    assert s["ttft_median"] == 1.5
    assert s["total_p90"] == 4.0


@pytest.fixture
def client(monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setattr(agent_service, "daily_usage", DailyUsage())
    yield TestClient(app)
    app.dependency_overrides.clear()


@pytest.fixture
def timing():
    capture = _TimingCapture()
    attach_timing(capture)
    yield capture
    logging.getLogger("api.agent.service").removeHandler(capture)


def test_run_scenario_records_calls_and_stream_timing(
    client: TestClient, timing: _TimingCapture
) -> None:
    graph = build_graph(
        fake_model(
            tool_call("search_clinics", {"menu_id": "rejuran-2cc"}),
            reply_message("리쥬란은 이곳이 싸요. 확인해 보세요"),
            reply_message("모레 귀국이면 괜찮아요."),
        ),
        tools=TOOLS,
        checkpointer=InMemorySaver(),
    )
    app.dependency_overrides[get_agent] = lambda: graph
    scenario = Scenario(
        "t1",
        "테스트",
        "ko",
        "두 턴",
        (Turn("리쥬란 싼 곳"), Turn("귀국은 모레예요")),
    )

    rows = _run_scenario(
        client, graph, scenario, "x", 1, _GraphLogCounter(), timing, model="m"
    )

    calls = [r for r in rows if r["kind"] == "call"]
    turns = [r for r in rows if r["kind"] == "turn"]
    # 비용을 모델 단가로 셀 수 있게 기록마다 모델을 남긴다.
    assert {r["model"] for r in rows} == {"m"}
    assert [(c["turn"], c["call_idx"], c["tools"]) for c in calls] == [
        (1, 0, ["search_clinics"]),
        (1, 1, []),
        (2, 0, []),
    ]
    assert [t["llm_calls"] for t in turns] == [2, 1]
    for t in turns:
        assert t["has_delta"]
        assert t["fallback"] is None
        assert t["failures"] == []
        assert 0 <= t["start_s"] <= t["ttft_s"] <= t["total_s"]

    # 서버 로그의 호출 시간이 기록에 남은 응답과 하나씩 맞고, 도구 시간은 도구 이름과 함께 남는다.
    assert [len(t["llm_s"]) for t in turns] == [2, 1]
    assert all(c["llm_s"] is not None and c["llm_s"] >= 0 for c in calls)
    assert [c["last"] for c in calls] == [False, True, True]
    assert [x["name"] for x in turns[0]["tool_s"]] == ["search_clinics"]
    assert turns[1]["tool_s"] == []
    # 구간을 나눌 서버 로그가 턴마다 남고, 답을 쓴 호출에는 answer 시작 시각이 있다.
    assert all(t["server"]["mode"] == "stream" for t in turns)
    assert calls[1]["t"]["answer"] is not None
    phases = turn_phases(turns[0])
    assert phases is not None and phases["sentence_wait"] >= 0


def test_roundtrip_summary_splits_middle_and_last_calls() -> None:
    def call(turn: int, idx: int, last: bool, output: int, llm_s: float | None) -> dict:
        return {
            **_call(turn, idx, read=0),
            "last": last,
            "output": output,
            "llm_s": llm_s,
        }

    rows = [
        call(1, 0, False, 100, 1.0),
        call(1, 1, False, 50, 3.0),
        call(1, 2, True, 400, 4.0),
        {
            **_turn(3.0, 5.0),
            "llm_calls": 3,
            "tool_s": [{"name": "search_clinics", "s": 0.2}],
        },
        call(2, 0, True, 200, 2.0),
        {**_turn(1.0, 2.0), "llm_calls": 1, "tool_s": []},
    ]

    s = summarize_roundtrips(rows)

    assert s["calls_hist"] == {1: 1, 3: 1}
    assert s["middle_output_per_turn"] == 75
    assert s["last_output_per_turn"] == 300
    assert s["middle_llm_median"] == 2.0
    assert s["last_llm_median"] == 3.0
    assert s["tool_median"] == {"search_clinics": 0.2}


def test_roundtrip_summary_reads_old_records_without_timing() -> None:
    rows = [_call(1, 0, read=0), {**_turn(1.0, 2.0), "llm_calls": 1}]

    s = summarize_roundtrips(rows)

    assert s["middle_llm_median"] is None and s["last_llm_median"] is None
    assert s["tool_median"] == {}


def _timed_turn(
    ttft: float, calls: list[dict], tools: list[dict], first_delta: float | None
) -> dict:
    return {
        **_turn(ttft, 10.0),
        "server": {
            "mode": "stream",
            "fallback": None,
            "total_s": 10.0,
            "first_delta_s": first_delta,
            "llm": calls,
            "tools": tools,
        },
    }


def test_turn_phases_split_the_answer_call() -> None:
    turn = _timed_turn(
        6.5,
        [
            {
                "start": 0.1,
                "first": 1.0,
                "text": None,
                "answer": None,
                "end": 2.0,
                "tools": ["plan_trip"],
            },
            {
                "start": 2.1,
                "first": 3.0,
                "text": 5.0,
                "answer": 5.5,
                "end": 9.0,
                "reasoning": 800,
            },
        ],
        [{"name": "plan_trip", "start": 2.0, "end": 2.05}],
        6.0,
    )

    p = turn_phases(turn)

    assert p["before_llm"] == pytest.approx(0.1)
    assert p["middle_llm"] == pytest.approx(1.9)
    assert p["tools"] == pytest.approx(0.05)
    # 2.1(마지막 호출 시작) - 0.1 - 1.9 - 0.05
    assert p["between"] == pytest.approx(0.05)
    assert p["last_wait"] == pytest.approx(0.9)
    assert p["last_thinking"] == pytest.approx(2.0)
    assert p["last_preamble"] == pytest.approx(0.5)
    assert p["sentence_wait"] == pytest.approx(0.5)
    assert p["after_text"] == pytest.approx(4.0)
    assert p["last_reasoning"] == 800


def test_turn_phases_skip_failed_calls_and_missing_logs() -> None:
    failed = {"start": 0.0, "end": 1.0, "error": "TimeoutError"}
    answer = {"start": 1.0, "first": 1.5, "text": 1.5, "answer": 2.0, "end": 3.0}
    empty = {"start": 0.0, "first": 0.5, "text": None, "answer": None, "end": 1.0}
    turn = _timed_turn(2.5, [failed, empty, answer], [], 2.5)

    p = turn_phases(turn)

    # 실패한 호출과 빈 응답이라 다시 보낸 호출은 도구 고르는 호출로 세지 않고 노드 사이에 들어간다.
    assert p["middle_llm"] == 0
    assert p["between"] == pytest.approx(1.0)
    assert p["last_thinking"] == 0
    assert turn_phases(_turn(1.0, 2.0)) is None
    # delta 없는 턴(질문 묶음만 보냄)은 문장 대기를 잴 수 없다.
    assert turn_phases(_timed_turn(3.0, [answer], [], None))["sentence_wait"] is None
    # 시세표 안내로 끝난 턴과, 도구를 부른 채 멈춘 턴(단계 한도 등)은 나누지 않는다.
    fallback = _timed_turn(3.0, [answer], [], 2.5)
    fallback["server"]["fallback"] = "error"
    assert turn_phases(fallback) is None
    stuck = {**answer, "tools": ["search_clinics"]}
    assert turn_phases(_timed_turn(3.0, [stuck], [], None)) is None


def test_summarize_phases_splits_ttft_by_thinking() -> None:
    def answer(reasoning: int) -> dict:
        return {
            "start": 0.0,
            "first": 1.0,
            "text": 1.0 + reasoning / 1000,
            "answer": 2.0 + reasoning / 1000,
            "end": 5.0,
            "reasoning": reasoning,
        }

    rows = [
        _timed_turn(10.0, [answer(2000)], [], 9.0),
        _timed_turn(4.0, [answer(0)], [], 3.0),
        _timed_turn(5.0, [answer(0)], [], 4.0),
    ]

    s = summarize_phases(rows)

    assert s["timed"] == 3
    assert s["last_thinking_turns"] == 1
    assert s["ttft_thinking"] == 10.0
    assert s["ttft_plain"] == 4.5
    # thinking 토큰 수를 모르는 턴은 어느 쪽에도 넣지 않는다.
    unknown = _timed_turn(20.0, [{**answer(0), "reasoning": None}], [], 19.0)
    s = summarize_phases([*rows, unknown])
    assert s["reasoning_unknown"] == 1
    assert s["ttft_plain"] == 4.5
    assert s["last_thinking"] == 0.0
