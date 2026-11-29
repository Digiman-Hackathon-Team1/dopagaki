"""한 턴의 LLM 호출과 도구 실행 시각을 모아 구조화 로그로 남긴다(설계 문서 6장 관측, #116).

시각은 모두 턴을 받은 때(`TurnTimer`를 만든 때)부터 잰 초다. LLM 호출마다 아래 시각을 남긴다.

- start: 호출을 보낸 때
- first: 첫 조각이 온 때. thinking을 하면 thinking 블록의 첫 조각이다
- text: 첫 글 조각이 온 때. thinking이 끝나고 응답 칸 JSON이 시작된 때다(도구만 부르면 없음)
- answer: 응답 칸 JSON에서 answer 글이 시작된 때(도구만 부르면 없음)
- end: 응답이 끝난 때

`/chat`(스트리밍 아님)은 조각을 받지 않아 first·text·answer가 없다. 메시지 본문·도구 입력은 건강 정보가
들어 있을 수 있어 남기지 않고, 도구 이름과 시각·토큰 수만 남긴다.
"""

import time
from threading import Lock
from typing import Any
from uuid import UUID

from langchain_core.callbacks import BaseCallbackHandler
from langchain_core.utils.json import parse_partial_json

# 로그 문장 머리말. 측정 스크립트는 로그 레코드의 `turn_timing` 값을 읽는다.
TIMING_LOG = "턴 시간"


def _sec(value: float | None) -> float | None:
    return None if value is None else round(value, 3)


class TurnTimer(BaseCallbackHandler):
    """그래프 실행 설정의 callbacks에 넣어 한 턴의 시각을 모은다. 도구는 병렬로 돌 수 있어 잠근다."""

    def __init__(self) -> None:
        self._t0 = time.perf_counter()
        self._lock = Lock()
        self._open: dict[UUID, dict[str, Any]] = {}
        self._raw: dict[UUID, str] = {}
        self.llm: list[dict[str, Any]] = []
        self.tools: list[dict[str, Any]] = []
        self.first_delta: float | None = None

    def now(self) -> float:
        return time.perf_counter() - self._t0

    def mark_first_delta(self) -> None:
        """스트림이 첫 답변 글(delta)을 보낸 때. 금액 검사 때문에 문장이 끝날 때까지 기다린 뒤다."""
        if self.first_delta is None:
            self.first_delta = self.now()

    # LLM 호출

    def on_chat_model_start(self, serialized, messages, *, run_id, **kwargs) -> None:
        with self._lock:
            self._open[run_id] = {
                "start": self.now(),
                "first": None,
                "text": None,
                "answer": None,
            }
            self._raw[run_id] = ""

    def on_llm_new_token(self, token, *, run_id, chunk=None, **kwargs) -> None:
        now = self.now()
        with self._lock:
            call = self._open.get(run_id)
            if call is None:
                return
            if call["first"] is None:
                call["first"] = now
            message = getattr(chunk, "message", None)
            # thinking 조각은 글(text)이 비어 있다. 도구 호출 조각은 응답 칸이 아니다.
            if message is None or getattr(message, "tool_call_chunks", None):
                return
            text = message.text
            if not text:
                return
            if call["text"] is None:
                call["text"] = now
            if call["answer"] is None:
                self._raw[run_id] += text
                parsed = parse_partial_json(self._raw[run_id])
                answer = parsed.get("answer") if isinstance(parsed, dict) else None
                if isinstance(answer, str) and answer:
                    call["answer"] = now

    def on_llm_end(self, response, *, run_id, **kwargs) -> None:
        now = self.now()
        with self._lock:
            call = self._open.pop(run_id, None)
            self._raw.pop(run_id, None)
        if call is None:
            return
        call["end"] = now
        message = None
        try:
            message = response.generations[0][0].message
        except (AttributeError, IndexError):
            pass
        usage = getattr(message, "usage_metadata", None) or {}
        details = usage.get("output_token_details") or {}
        call["output"] = usage.get("output_tokens")
        call["reasoning"] = details.get("reasoning")
        call["tools"] = [c["name"] for c in getattr(message, "tool_calls", None) or []]
        with self._lock:
            self.llm.append(call)

    def on_llm_error(self, error, *, run_id, **kwargs) -> None:
        now = self.now()
        with self._lock:
            call = self._open.pop(run_id, None)
            self._raw.pop(run_id, None)
            if call is not None:
                call.update(end=now, error=type(error).__name__)
                self.llm.append(call)

    # 도구 실행

    def on_tool_start(self, serialized, input_str, *, run_id, **kwargs) -> None:
        name = kwargs.get("name") or (serialized or {}).get("name")
        with self._lock:
            self._open[run_id] = {"name": name, "start": self.now()}

    def on_tool_end(self, output, *, run_id, **kwargs) -> None:
        self._end_tool(run_id, None)

    def on_tool_error(self, error, *, run_id, **kwargs) -> None:
        self._end_tool(run_id, type(error).__name__)

    def _end_tool(self, run_id: UUID, error: str | None) -> None:
        now = self.now()
        with self._lock:
            tool = self._open.pop(run_id, None)
            if tool is None:
                return
            tool["end"] = now
            if error:
                tool["error"] = error
            self.tools.append(tool)

    # 기록

    def record(self, *, mode: str, fallback: str | None) -> dict[str, Any]:
        """로그에 남길 값. LLM 호출과 도구는 시작 순서로 둔다."""
        with self._lock:
            llm = sorted(self.llm, key=lambda c: c["start"])
            tools = sorted(self.tools, key=lambda t: t["start"])
        times = ("start", "first", "text", "answer", "end")
        return {
            "mode": mode,
            "fallback": fallback,
            "total_s": _sec(self.now()),
            "first_delta_s": _sec(self.first_delta),
            "llm": [
                {
                    **{k: _sec(c.get(k)) for k in times},
                    **{
                        k: c[k]
                        for k in ("output", "reasoning", "tools", "error")
                        if k in c
                    },
                }
                for c in llm
            ],
            "tools": [
                {
                    "name": t["name"],
                    "start": _sec(t["start"]),
                    "end": _sec(t["end"]),
                    **({"error": t["error"]} if "error" in t else {}),
                }
                for t in tools
            ],
        }
