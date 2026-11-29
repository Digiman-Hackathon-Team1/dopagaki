"""한 턴의 LLM 호출과 도구 실행 시각을 모아 구조화 로그로 남긴다(설계 문서 6장 관측, #116).

시각은 모두 턴을 받은 때(`TurnTimer`를 만든 때)부터 잰 초다. LLM 호출마다 아래 시각을 남긴다.

- start: 호출을 보낸 때
- first: 내용이 있는 첫 조각이 온 때. thinking을 하면 thinking 블록의 첫 조각이다. 사용량만 담긴 빈 시작
  조각(Anthropic `message_start`)은 세지 않는다
- text: 첫 글 조각이 온 때. thinking이 끝나고 응답 칸 JSON이 시작된 때다(도구만 부르면 없음)
- answer: 응답 칸 JSON에서 answer 글이 시작된 때(도구만 부르면 없음)
- end: 응답이 끝난 때

턴에는 스트림이 첫 답변 글(delta)과 done을 보낸 때도 남긴다. SDK가 안에서 다시 보낸 요청(`max_retries`)은
따로 보이지 않고 그 호출의 start~first에 들어간다.

`/chat`(스트리밍 아님)은 조각을 받지 않아 first·text·answer가 없다. 메시지 본문·도구 입력은 건강 정보가
들어 있을 수 있어 남기지 않고, 도구 이름과 시각·토큰 수만 남긴다.
"""

import time
from collections.abc import Callable
from threading import Lock
from typing import Any
from uuid import UUID

from langchain_core.callbacks import BaseCallbackHandler
from langchain_core.utils.json import parse_partial_json

from api.agent.schemas import AgentReply

# 로그 문장 머리말. 측정 스크립트는 로그 레코드의 `turn_timing` 값을 읽는다.
TIMING_LOG = "턴 시간"
# 응답 칸에서 answer 뒤에 오는 칸. 이 중 하나가 보이면 answer가 끝난 것이라 더 읽지 않는다.
_FIELDS = list(AgentReply.model_fields)
_AFTER_ANSWER = set(_FIELDS[_FIELDS.index("answer") + 1 :])


def _sec(value: float | None) -> float | None:
    return None if value is None else round(value, 3)


class TurnTimer(BaseCallbackHandler):
    """그래프 실행 설정의 callbacks에 넣어 한 턴의 시각을 모은다. 도구는 병렬로 돌 수 있어 잠근다."""

    # 비동기 실행(ainvoke·astream)에서도 조각마다 스레드 풀로 넘기지 않고 그 자리에서 부른다. 하는 일이 가벼워
    # 이벤트 루프를 막지 않고, 시각도 조각이 온 때와 어긋나지 않는다.
    run_inline = True

    def __init__(self, clock: Callable[[], float] = time.perf_counter) -> None:
        self._clock = clock
        self._t0 = clock()
        self._lock = Lock()
        self._open: dict[UUID, dict[str, Any]] = {}
        self._raw: dict[UUID, str | None] = {}
        self.llm: list[dict[str, Any]] = []
        self.tools: list[dict[str, Any]] = []
        self.first_delta: float | None = None
        self.done: float | None = None

    def now(self) -> float:
        return self._clock() - self._t0

    def mark_first_delta(self) -> None:
        """스트림이 첫 답변 글(delta)을 보낸 때. 금액 검사 때문에 문장이 끝날 때까지 기다린 뒤다."""
        if self.first_delta is None:
            self.first_delta = self.now()

    def mark_done(self) -> None:
        """스트림이 done을 보낸 때. 그 뒤의 대화 보관·잠금 해제는 total_s에만 들어간다."""
        if self.done is None:
            self.done = self.now()

    # LLM 호출

    def on_chat_model_start(self, serialized, messages, *, run_id, **kwargs) -> None:
        with self._lock:
            self._open[run_id] = {
                "start": self.now(),
                "first": None,
                "text": None,
                "answer": None,
            }
            # 응답 칸 JSON을 모은 글. answer 시작이나 answer 뒤 칸을 찾으면 None으로 두고 더 읽지 않는다.
            self._raw[run_id] = ""

    def on_llm_new_token(self, token, *, run_id, chunk=None, **kwargs) -> None:
        now = self.now()
        message = getattr(chunk, "message", None)
        if message is None:
            return
        tool_chunks = getattr(message, "tool_call_chunks", None)
        # 사용량만 담긴 빈 조각(시작·끝)은 첫 조각으로 세지 않는다.
        if not message.content and not tool_chunks:
            return
        with self._lock:
            call = self._open.get(run_id)
            if call is None:
                return
            if call["first"] is None:
                call["first"] = now
            # thinking 조각은 글(text)이 비어 있다. 도구 호출 조각은 응답 칸이 아니다.
            text = "" if tool_chunks else message.text
            if not text:
                return
            if call["text"] is None:
                call["text"] = now
            raw = self._raw.get(run_id)
            if raw is None:
                return
            raw += text
            self._raw[run_id] = raw
        try:
            parsed = parse_partial_json(raw)
        except ValueError:
            # 응답 칸 앞에 JSON이 아닌 글이 오면 answer 시작을 잴 수 없다.
            parsed = None
        if not isinstance(parsed, dict):
            if parsed is None and not raw.lstrip().startswith("{"):
                with self._lock:
                    self._raw[run_id] = None
            return
        answer = parsed.get("answer")
        found = isinstance(answer, str) and bool(answer)
        if found or parsed.keys() & _AFTER_ANSWER:
            with self._lock:
                if found and call["answer"] is None:
                    call["answer"] = now
                self._raw[run_id] = None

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
            "done_s": _sec(self.done),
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
